/** Формы данных «МиниГена» — общий контракт окна и моста. */

/**
 * Режим копии (заказ владельца 25.11, промт #131):
 * - `own` — свой репозиторий на GitHub, PR — в общий репозиторий программы;
 * - `shared` — папка в общем репозитории программы (дефолт после согласия);
 * - `local` — только локально, без сети: правки в локальном git-репозитории,
 *   PR не открывается, обмен с другими копиями недоступен.
 */
export type CopyMode = 'own' | 'shared' | 'local'

/** Режим копии — подпись и что режим значит (для окна). */
export interface CopyModeOption {
  id: CopyMode
  label: string
  hint: string
}

/** Обмен наработками: доступен ли и почему — если нет. */
export interface CopyExchange {
  available: boolean
  transport: string
  pool: string
  pool_exists?: boolean
  why: string
}

/** Локальный git-репозиторий правок (режим «только локально»). */
export interface CopyLocalRepo {
  path: string
  exists: boolean
  commit?: string
  branch?: string
  dirty?: boolean
  remotes?: string
}

/** Ответ на вопрос первого запуска (хранится в родословной копии). */
export interface CopyFirstRun {
  asked: boolean
  agreed: boolean
  mode: string
  answered_at: number
  instance: string
}

/** Текст вопроса первого запуска: репозиторий, папка, что даёт, отказ. */
export interface CopyOffer {
  title: string
  repository: string
  folder: string
  gives: string[]
  if_refuse: string[]
  who: string
  modes: CopyModeOption[]
}

/** Снимок первого запуска и режима копии (ответ моста `copy.first_run`). */
export interface CopyFirstRunSnapshot {
  first_run: CopyFirstRun
  offer: CopyOffer
  /** '' — режим не определён (мост не ответил или состояние неизвестно) */
  mode: CopyMode | ''
  mode_label: string
  exchange: CopyExchange
}

/** Состояние клона копии (ответ моста `clone.status`). */
export interface CloneStatus {
  instance_id?: string
  family?: string
  generation?: number
  clone_dir: string
  clone_exists: boolean
  pool_dir: string
  pool_exists: boolean
  copy_repo: string
  upstream: string
  branch?: string
  dirty?: boolean
  remotes?: Record<string, string>
  /** '' — режим не определён (мост не ответил или состояние неизвестно) */
  mode: CopyMode | ''
  mode_label: string
  exchange: CopyExchange
  /** локальный репозиторий — есть не всегда (мост отвечает не всегда) */
  local_repo?: CopyLocalRepo
  /** ответ на вопрос первого запуска — есть не всегда */
  first_run?: CopyFirstRun
}

/**
 * Рейтинг гена по всем копиям (промт КАРМАНА #187): сколько голосов и
 * средняя оценка от 1 до 10 (звёздочки).
 *
 * ⚠️ Голос **одной копии** на ген: повторная оценка заменяет прежнюю, а
 * среднее считается по всем копиям, что голосовали. Наружу уходят только
 * идентификаторы копий (D-038) — ни имён машин, ни путей.
 */
export interface GeneRating {
  votes: number
  average: number
  /** моя оценка (0 — я не голосовал) */
  my_vote: number
  /** копии, которые голосовали */
  voters?: string[]
}

/** Ген пула наработок. */
export interface GeneRecord {
  id: string
  title: string
  summary: string
  author: string
  created_at: number
  files: string[]
  base_commit?: string
  path?: string
  /** рейтинг гена (число голосов и средняя оценка) */
  rating?: GeneRating
  /** трогает ли ген внешний вид программы (темы, стили, иконки, шрифты) */
  touches_appearance?: boolean
  /** какие именно файлы трогают внешний вид */
  appearance_files?: string[]
  /**
   * Вид гена: `program-update` — это **обновление программы** (опубликовано
   * как ген, заказ владельца 29.11: обмен обновлениями по модели бактерий).
   */
  kind?: string
  /**
   * Чужие гены, на которых вырос этот (ген внутри гена — бактерия с
   * плазмидой, внутри которой чужая).
   */
  carries?: string[]
}

/** Чужая наработка, которую стоит посмотреть (ответ моста `genes.suggest`). */
export interface GeneSuggestion extends GeneRecord {
  score: number
  why: string
  fits: boolean
  /** откатывали ли этот ген в другой копии */
  rolled_back_elsewhere?: boolean
  /** копии, которые откатывали ген */
  rolled_back_by?: string[]
}

/**
 * Ген, который эта копия **не ставит**: откатывала или пометила «не ставить».
 *
 * ⚠️ Такие гены не попадают в список чужих наработок — они видны отдельной
 * строкой с пометкой (промт КАРМАНА #187).
 */
export interface GeneNotWanted extends GeneRecord {
  /** почему не ставим: «уже ставили и откатывали» / «помечен «не ставить»» */
  why: string
}

/**
 * Ген, который эта копия **внедрила**: с коммитом, куда он встал.
 *
 * ⚠️ Именно этот список — то, что можно **откатить**: откат отменяет
 * конкретный коммит (промт КАРМАНА #187).
 */
export interface GeneInstalled {
  id: string
  gene: string
  title: string
  author: string
  /** свой коммит этой копии, куда ген встал */
  commit: string
  /** база гена (на чём он сделан у автора) */
  base_commit: string
  /** ветка, где стоит ген */
  branch: string
  /** когда внедрили (мс) */
  ts: number
  /** откатан ли уже */
  rolled_back: boolean
  rating?: GeneRating
}

/**
 * Агент, запущенный **внутри** «МиниГена» (заказ владельца 28.11).
 *
 * ⚠️ Чат с агентом можно закрыть — агент от этого не останавливается, а его
 * вопрос («подтвердите действие») виден в списке: закрытый чат не должен
 * прятать вопрос, на который ждут ответа.
 */
export interface AgentChat {
  /** Ключ чата: `agent:<слаг>`. */
  key: string
  slug: string
  title: string
  /** Область агента (где его вход). */
  area: string
  /** Рабочее место агента (его репозиторий). */
  repo: string
  started_at: number
  /**
   * Режим запуска агента (промт КАРМАНА #283): `desktop` (свой десктоп) /
   * `tab` (вкладка в «МиниГене») / `headless` (вовсе без окна).
   *
   * ⚠️ Агент **без своего десктопа** — тоже работающий: его область видна
   * сторожу и лечащему, вход обновляется, «вендор ответил 401» не повторяется.
   */
  mode?: string
  /** Режим словами (мост отдаёт те же слова, что и окно). */
  mode_title?: string
  /** Сессия рантайма (если есть) — её можно архивировать и продолжить. */
  session_id?: string
  /** Процесс агента без окна (0 — нет). */
  pid?: number
  /**
   * Сколько памяти ест агент (МБ) — по его режиму (промт КАРМАНА #511).
   *
   * ⚠️ У вкладки в «МиниГене» своей памяти нет: она живёт **в окне
   * программы**, и её стоимость общая. 0 ⇒ «не измерено», а не «ноль».
   */
  ram_mb?: number
  /**
   * Рабочее дерево нитки (путь папки, в которой агент работает).
   *
   * ⚠️ Промт КАРМАНА #477: две нитки одного репозитория в **разных**
   * деревьях не конфликтуют — «одна область — одна сессия» относится к
   * одному рабочему дереву, а не к репозиторию. Поэтому в списке видно,
   * где именно работает нитка.
   */
  worktree?: string
  /** Ветка нитки в этом дереве (пусто — неизвестно). */
  branch?: string
  /** Ожидающий вопрос агента (если есть). */
  pending?: PendingAction | null
  /** Сколько реплик в переписке. */
  messages: number
  /** Чат открыт в окне прямо сейчас. */
  open: boolean
  /**
   * Идёт ли сейчас ход агента (мост знает — он и ведёт ход).
   *
   * ⚠️ Заказ владельца 04.12: отработавшая нитка и работающая выглядели
   * одинаково («всё молчит»). Теперь видно, кто **работает** сейчас.
   */
  busy?: boolean
  /**
   * Итог последнего хода: `done` / `limit` / `stopped` / `confirm` / …
   *
   * ⚠️ `limit` — ход уперся в лимит шагов: работа **не закончена** (живой
   * случай 04.12: ответ заканчивался «достигнут лимит шагов», а нитка
   * выглядела сделанной).
   */
  last_status?: string
  /**
   * Чужой агент — круг флота (промт КАРМАНА #472).
   *
   * ⚠️ Запись `agent:fleet-<область>` пишет круг, а не программа: свой реестр
   * её не переписывает и не считает своей. Окно показывает такого агента
   * (владелец видит, где кто работает), но управлять им не предлагает —
   * управляет круг.
   */
  foreign?: boolean
}

/** Подсказки наработок. */
export interface GeneSuggestions {
  suggestions: GeneSuggestion[]
  fits: number
  my_files: string[]
  transport: string
  available: boolean
  why: string
  /** гены, которые эта копия откатывала или помечала «не ставить» */
  not_wanted?: GeneNotWanted[]
  /** сколько из них именно откатывали */
  rolled_back?: number
  /** гены, которые эта копия внедрила (их можно откатить) */
  installed?: GeneInstalled[]
}

/**
 * Инструкция по установке «МиниГена» на другой компьютер (заказ владельца
 * 26.11): что отправить знакомому, чтобы он поставил программу у себя.
 */
export interface InstallGuide {
  ok: boolean
  /** заголовок инструкции (первая строка файла) */
  title: string
  /** текст инструкции — его окно показывает и кладёт в буфер обмена */
  text: string
  /** путь к файлу инструкции на машине */
  path: string
  /** откуда взят: «исходники» или «папка программы» */
  source: string
  /** путь к установщику (пусто — установщика рядом нет) */
  installer: string
  /** папка с установщиком */
  installer_dir: string
  /** адрес репозитория программы (куда клонировать) */
  repo: string
  /** что не так и что делать (когда `ok` — пусто) */
  why?: string
  error?: string
}

/** Ответ моста на действие с генами (публикация, внедрение, обмен). */
export interface GeneActionResult {
  ok?: boolean
  gene?: string
  pr?: string
  branch?: string
  /** свой коммит, куда ген встал (по нему ген потом откатывается) */
  commit?: string
  local_only?: boolean
  path?: string
  files?: number | string[]
  added?: string[]
  skipped?: string[]
  /** оценка, которую поставили */
  score?: number
  /** число голосов за ген */
  votes?: number
  /** средняя оценка по всем копиям */
  average?: number
  /** помечен ли ген «не ставить» */
  not_wanted?: boolean
  /** ген трогает внешний вид: нужно решение владельца */
  needs_appearance_decision?: boolean
  /** какие файлы трогают внешний вид */
  appearance_files?: string[]
  why?: string
  error?: string
}

/**
 * Токен копии (заказ владельца 25.11, промт #130): подтверждает право
 * копии работать **со своей папкой**. Значения секрета в ответе нет —
 * только путь, отпечаток и признак привязки.
 */
export interface CopyTokenStatus {
  has_token: boolean
  /** отпечаток токена (идентификатор) — секрета не раскрывает */
  token_id: string
  /** маска значения (видны только последние четыре знака) */
  masked: string
  /** где лежит токен: стор на машине, вне репозитория */
  path: string
  source?: string
  instance_id: string
  /** папка копии в общем репозитории: copies/<идентификатор копии>/ */
  folder: string
  issued_at: number
  /** токен подтверждён под свою папку */
  bound: boolean
  reason: string
}

/** Заявка копии на токен — что пришло владельцу в «МиниГене». */
export interface CopyTokenRequest {
  id: string
  instance_id: string
  name: string
  folder: string
  family: string
  generation: number
  fork_commit: string
  /** отпечаток подписи копии */
  key_id: string
  signed_at: number
  signature: string
  /** «своя копия» / «чужая копия» — по родословной и подписи */
  relation: string
  signature_state: string
  created: string
  archived: boolean
}

/** Результат выпуска токена: значение показывается один раз (владельцу). */
export interface CopyTokenIssue {
  ok?: boolean
  token?: string
  token_id?: string
  proof?: string
  instance_id?: string
  folder?: string
  issued_at?: number
  path?: string
  why?: string
  error?: string
}

/** Проверка доступа копии (ответ моста `copy.token_check`). */
export interface CopyTokenCheck {
  ok: boolean
  folder: string
  token_id: string
  reason: string
}


/**
 * Область, найденная на машине (промт КАРМАНА #511 — «перехват живого
 * десктопа»).
 *
 * ⚠️ Источник — **каталоги данных** `%USERPROFILE%\.minimax-areas\*` плюс
 * процессы MiniMax Code. Поэтому здесь есть и области, которых нет в реестре
 * программы: владелец открыл десктоп, а область в реестр не заведена.
 */
export interface DesktopArea {
  /** Имя каталога области (`p-brain2`) — ключ во всём мире моста. */
  key: string
  /** Слаг из реестра программы (пусто — область в реестре не заведена). */
  slug: string
  /** Название области для глаза владельца. */
  title: string
  /** Папка проекта (из реестра или из командной строки живого десктопа). */
  folder: string
  /** Каталог данных области на диске. */
  dir: string
  /** Знает ли программа эту область (заведена ли в реестре). */
  registered: boolean
  /** Запущен ли в этой области сейчас MiniMax Code. */
  live: boolean
  /** pid процессов десктопа. */
  pids: number[]
  /** Сколько памяти ест десктоп этой области (МБ). */
  ram_mb: number
  /** Сколько процессов у десктопа. */
  procs: number
  /** Папка, которую открыл десктоп. */
  workspace: string
  /** Есть ли каталог области на диске. */
  exists: boolean
  /** Открытые в области сессии (только у живого десктопа). */
  sessions: SessionVerdict[]
}

/** Как прошёл поиск живых десктопов — мост отвечает честно. */
export interface DesktopScan {
  /** Удалось ли узнать **сейчас**. */
  ok: boolean
  /** Причина неудачи (пусто — всё в порядке). */
  why: string
  /** Список прошлый: запрос не удался, десктоп мог и не закрыться. */
  stale: boolean
  /** Идёт ли запрос прямо сейчас. */
  scanning: boolean
}

/** Снимок «живого десктопа» (ответ моста `desktop.discover`). */
export interface DesktopSnapshot {
  areas: DesktopArea[]
  /** Области, где MiniMax Code запущен **сейчас**. */
  desktops: DesktopArea[]
  /** Как прошёл поиск десктопов (неудача — с причиной). */
  scan?: DesktopScan
  /** Где программа ищет области. */
  root: string
  /** Откуда взялся список — словами (для окна и для отчёта). */
  source: string
  known: boolean
}

/** Ответ моста на отправку команды в живую сессию. */
export interface DesktopSendResult {
  started?: boolean
  token?: string
  area?: string
  session_id?: string
  channel?: string
  /** Отправка закончилась (итог известен). */
  done?: boolean
  /** Команда принята. */
  ok?: boolean
  /** Почему — словами (при отказе — честная причина). */
  why?: string
  /** Подробность отказа (сводка сессии целиком). */
  detail?: string
  /** Реплику сессия приняла (а не «процесс пошёл»). */
  delivered?: boolean
  error?: string
}

export interface AccountState {
  email?: string
  expires_at?: number | null
  app_status?: string
  has_record?: boolean
  has_refresh?: boolean
  state?: string
}

export interface SessionVerdict {
  session_id: string
  title: string
  status: string
  verdict: string
  reason: string
  fill?: number | null
  peak_fill?: number
  turn_status?: string
  updated_at_ms: number
  broken_kids?: number
  last_text?: string
}

/**
 * Счётчик активности области (промт КАРМАНА #208).
 *
 * ⚠️ Считает **автомат аккаунтов** (по журналу), а не человек на глаз:
 * - `granted` — сколько раз Карман отдал области аккаунт;
 * - `updated` — сколько раз автомат обновил вход области этим аккаунтом;
 * - `total` — сумма (её и показывает окно и по ней строит порядок);
 * - `last` — когда было последнее такое событие.
 */
export interface AreaActivity {
  granted: number
  updated: number
  total: number
  last?: string
}

export interface Area {
  slug: string
  title: string
  folder: string
  karman: string
  /**
   * Автомат аккаунтов области. ⚠️ Промт КАРМАНА #182: ручного режима больше
   * нет — значение **всегда `true`**, и выключить его нечем (колонка «Режим»
   * убрана из окна). Поле осталось, потому что мост и встроенная нейросеть
   * читают его как состояние области.
   */
  autoheal: boolean
  dir: string
  running: boolean
  exists: boolean
  account: AccountState
  sessions: SessionVerdict[]
  points?: AccountState & { points_today?: number; next_points?: number; state?: string }
  /**
   * Счётчик активности области (промт КАРМАНА #208): сколько раз она
   * получала аккаунты и обновления аккаунтов из Кармана. Считает автомат
   * аккаунтов по журналу — значение приходит из моста, а не считается в окне.
   */
  activity?: AreaActivity
  /**
   * Переключатель «водитель проекта» (промт КАРМАНА #174, слова владельца —
   * #177; **два** положения — заказ владельца 27.11): «Миниген» (`automaton`)
   * или «Оператор» (`none`).
   *
   * ⚠️ В **ядре** значение `manager` («Внешнее управление») осталось — это ответ
   * **правила** (в области работает Управляющий ⇒ водит он). Для переключателя
   * «Внешнее управление» и «Оператор» — одно и то же положение: управление
   * внешнее, а оператор или другой агент — без разницы.
   *
   * Пустое значение (или `auto`) — «по правилу» (если в области работает
   * Управляющий, водит он, иначе — МиниГен). Это **не пункт переключателя**:
   * в кнопках их ровно две, а «по правилу» — правило ядра для области, где
   * водитель ещё не выбран явно.
   */
  driver?: string
  /** Кто водит сессиями **сейчас** (по переключателю или по правилу). */
  driverNow?: DriverState
  /**
   * Режим запуска агента, объявленный **областью** (промт КАРМАНА #283).
   *
   * ⚠️ Пусто — область своего режима не объявила ⇒ действует общий режим по
   * умолчанию (машинная настройка). Значение — **локальное**: конфиг областей
   * живёт только на машине (канон владельца 27.11).
   */
  launch?: string
  /** Действующий режим (его уже посчитал мост). */
  launchEffective?: string
  /** Действующий режим словами. */
  launchTitle?: string
}

/** Кто водит сессиями проекта — с причиной (для окна и отчёта). */
export interface DriverState {
  driver: string
  title: string
  why: string
  source: string
}

/**
 * Что удалится вместе с агентом (промт КАРМАНА #208). Показывается
 * владельцу **до** удаления — решение должно быть видно, а не молчаливым.
 */
export interface DeleteTarget {
  /** что это: «рабочая папка проекта», «паспорта ниток области», … */
  what: string
  path: string
  exists: boolean
}

/**
 * Состояние синхронизации агента с GitHub: всё ли отправлено.
 * Если нет — удаление не проходит, и видно, что именно осталось.
 */
export interface AgentGitSync {
  is_repo: boolean
  branch: string
  remote: string
  upstream: string
  /** незакоммиченные правки (файлы) */
  dirty: string[]
  /** неотправленные коммиты (строки `git log`) */
  unpushed: string[]
  ok: boolean
  why: string
}

/** План удаления агента (ответ моста `areas.delete_agent` без `confirm`). */
export interface AgentDeletePlan {
  ok?: boolean
  planned?: boolean
  slug: string
  title: string
  folder: string
  targets: DeleteTarget[]
  git: AgentGitSync
  can_delete: boolean
  why: string
  note?: string
  error?: string
}

/** Результат удаления агента (ответ моста `areas.delete_agent` с `confirm`). */
export interface AgentDeleteResult {
  ok: boolean
  slug?: string
  /** что удалено (список строк) */
  removed?: string[]
  /** что НЕ удалось и почему */
  failed?: { what: string; path?: string; why?: string }[]
  /** процессы остановлены? */
  stopped?: { stopped?: boolean; killed?: number; why?: string }
  git?: AgentGitSync
  note?: string
  error?: string
}

export interface NetworkPath {
  name: string
  proxy: string
  role: string
  alive: boolean
  code: number
  country: string
  ip: string
  note: string
}

export interface NetworkState {
  paths: NetworkPath[]
  vendor: Record<string, unknown>
  proxy: Record<string, unknown>
  stable: boolean
  last_run: Record<string, unknown>
  probed: boolean
}

export interface StatsArea {
  slug: string
  total: number
  reasons: Record<string, number>
  last: string
  running: boolean
}

export interface StatsEvent {
  ts: string
  slug: string
  kind: string
  reason: string
  text: string
}

export interface Stats {
  at: number
  days: number
  restarts: number
  network_events: number
  by_reason: Record<string, number>
  by_kind: Record<string, number>
  by_area: StatsArea[]
  events: StatsEvent[]
  areas_total: number
  areas_running: number
}

export interface JournalLine {
  ts: string
  text: string
}

export interface Settings {
  refreshMs: number
  journalTail: number
  manageDaemons: boolean
  modelArea: string
  model: string
  /** окно контекста модели (0 = взять родное значение области/модели) */
  modelContext: number
  /** уровень эффорта модели ('' = взять родное значение области/модели) */
  modelEffort: string
  /** разложить выбранные настройки по рабочим областям */
  modelApplyToAreas: boolean
  confirmDangerous: boolean
  statsWindow: number
  /** где исходники программы (для правок и PR) */
  codeRepo: string
  /** реестр агентов «МиниГена» (репозиторий на GitHub) */
  agentsRegistry: string
  /** где живут рабочие репозитории агентов */
  agentsWorkspace: string
  /** где лежат промты: в базе «МиниГена» или на внешнем ресурсе */
  promptStore: 'local' | 'karman'
  /** раздавать ли промты рабочим областям без живого оператора */
  promptAutoDispatch: boolean
  /** совет специалистов: обсуждать ли новое задание перед работой */
  councilEnabled: boolean
  /** сколько ролей совета реально отвечают на задачу (совет дорог) */
  councilMaxRoles: number
  /** сколько раундов задачи может занять совет специалистов */
  councilRounds: number
  /** гарантированный запас шагов для работы после обсуждения совета */
  councilWorkFloor: number
  /** режим копии: '' (не выбран), 'own', 'shared', 'local' */
  copyMode: CopyMode | ''
  /** репозиторий копии (в режиме «свой репозиторий») */
  copyRepo: string
  /** где лежит токен копии (в сторе на машине, вне репозитория) */
  copyTokenPath: string
  /** отпечаток токена (секрета не раскрывает) */
  copyTokenId: string
  /** папка копии в общем репозитории: copies/<идентификатор копии>/ */
  copyTokenFolder: string
  /** раздел КАРМАНА, куда уходят заявки на токен */
  copyRequestsSection: string
}

export interface ToolCall {
  tool: string
  args: Record<string, unknown>
  result: unknown
  approved?: boolean
}

export interface PendingAction {
  tool: string
  args: Record<string, unknown>
  reason: string
  call_id: string
  /**
   * Действие ждало подтверждения **до** перезапуска окна (промт #129).
   *
   * ⚠️ Честная пометка для владельца: он отвечает на вопрос, заданный до
   * перезапуска, — а не на новый.
   */
  restored?: boolean
}

export interface ChatReply {
  status: 'done' | 'confirm' | 'unavailable' | 'error'
  text: string
  error?: string
  calls: ToolCall[]
  pending?: PendingAction
}

/**
 * Файл, приложенный оператором к чату «Управляющий» (промт #90).
 *
 * Оператор прикладывает файлы кнопкой или перетаскиванием — содержимое уходит
 * модели в контекст. Окно **не читает диск**: файл читает мост, окно знает
 * только имя, вид и размер.
 */
export interface ChatAttachment {
  /** имя файла (как его видит оператор) */
  name: string
  /** вид: `text` | `image` | `document` | `unknown` */
  kind: string
  /** размер в байтах */
  size: number
  /** прочитан ли мостом (у файла в истории это уже известно) */
  ok?: boolean
  /** полный путь на машине — нужен мосту, окну только для отправки */
  path?: string
}

/**
 * Реплика чата «Управляющий» — то, что видит владелец.
 *
 * ⚠️ Это **видимая** история, а не техническая: она лежит на диске машины
 * (`%LOCALAPPDATA%\minigen-gui\chat-history.json`) и восстанавливается при
 * перезапуске окна. Вызовы инструментов лежат здесь же, но в окне показываются
 * свёрнутыми («Что сделано: N действий») — подробности открываются по клику.
 */
export interface ChatMessage {
  role: 'user' | 'assistant' | 'system'
  text: string
  calls?: ToolCall[]
  /** файлы, приложенные оператором к этой реплике (промт #90) */
  attachments?: ChatAttachment[]
  /** когда реплика (мс) */
  at?: number
  /**
   * Итог хода модели: `done` / `limit` / `stopped` / `confirm`.
   *
   * ⚠️ `limit` — ход уперся в лимит шагов: работа **не закончена** (живой
   * случай 04.12: нитка выглядела сделанной, а работа висела на полпути).
   */
  status?: string
}

export interface Snapshot {
  at: number
  areas: Area[]
  network: NetworkState
  daemons: DaemonStatus
  stats: Stats
  config_error: string
  /**
   * Агенты, запущенные **внутри** «МиниГена» (заказ владельца 28.11).
   *
   * ⚠️ Едут в снимке, а не отдельным запросом: мост обслуживает команды
   * по очереди, и лишний запрос в очередь задерживал другие вкладки.
   */
  agent_chats?: AgentChat[]
  journal_path: string
  areas_root: string
  daemon_dir: string
}

export interface DaemonInfo {
  name: string
  role: string
  script: string
  exists: boolean
  alive: boolean
  pids: number[]
}

export interface SupervisorInfo {
  pid: number
  path: string
  since?: number
  alive: boolean
  /** Надзиратель — этот самый процесс (окно программы). */
  is_self?: boolean
}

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

export interface ProgramVersion {
  commit: string
  installed_at: number
  source: string
  installed: boolean
  running_from: string
}

/** Шаг обновления программы — одна строка журнала. */
export interface UpdateStep {
  ts: number
  step: string
  status: 'info' | 'ok' | 'error'
  text: string
}

/** Что есть в репозитории (по последней проверке). */
export interface UpdateAvailable {
  commit: string
  behind: number
  repo: string
  remote: string
  ok?: boolean
  why?: string
  up_to_date?: boolean
  installed?: ProgramVersion
}

/** Состояние обновления — окно спрашивает его раз в секунду. */
export interface UpdateState {
  running: boolean
  steps: UpdateStep[]
  installed: ProgramVersion
  available: UpdateAvailable
  last: { ok?: boolean; why?: string; at?: number; installed?: ProgramVersion }
  repo: string
}

/** Модель — с её **родными** настройками (как объявляет платформа). */
export interface ModelEntry {
  id: string
  name: string
  context_default: number
  context_options: number[]
  context_hints: Record<string, string>
  effort_options: string[]
  effort_default: string
  max_output: number
  variants: { id: string; thinking: Record<string, unknown> }[]
  reasoning: boolean
}

/** Каталог моделей провайдера области + что используется сейчас. */
export interface ModelCatalog {
  provider: string
  provider_name: string
  npm: string
  models: ModelEntry[]
  default_model: string
  area_context: number
  area_effort: string
  area_variant: string
  config_path: string
  area?: string
  effective?: {
    provider: string
    model: string
    context: number
    effort: string
    variant: string
    max_output: number
    effort_options: string[]
    context_options: number[]
  }
}

export interface BridgeEvent {
  kind: 'bridge-status' | 'bridge-error'
  message: string
  alive: boolean
}

/**
 * Родословная копии (ответ моста `lineage.show`).
 */
export interface LineageInfo {
  instance: {
    instance_id?: string
    family?: string
    generation?: number
    birth?: number
    fork_of?: { commit?: string; installed_at?: number }
    parent?: { instance?: string; gene?: string; commit?: string }
    genes?: { gene?: string; from?: string; commit?: string; ts?: number }[]
    copy_repo?: string
    upstream?: string
  }
  history?: { ts?: number; event?: string; [key: string]: unknown }[]
  instance_file?: string
  ledger_file?: string
}

/**
 * Карта родословной: паутина копий «МиниГена» и генов между ними
 * (заказ владельца 24.11). Собирается из пула наработок: каждая копия
 * дописывает в пул свои связи (рождение, публикация гена, внедрение чужого).
 */
export interface GeneMapCopy {
  instance: string
  generation: number
  born_at: number
  fork_commit: string
  parent: { instance?: string; gene?: string; commit?: string }
  genes_made: string[]
  genes_taken: string[]
  taken_by: string[]
  repo: string
  upstream: string
  is_self: boolean
}

export interface GeneMapGene {
  id: string
  author: string
  title: string
  summary: string
  base_commit: string
  created_at: number
  state: 'published' | 'adopted' | 'retracted' | string
  taken_by: string[]
  replaced_by: string
  why_retracted: string
}

export interface GeneMapEdge {
  from: string
  to: string
  kind: 'made' | 'took' | 'born' | 'forked' | 'replaced' | string
}

export interface GeneMap {
  self: {
    instance: string
    generation: number
    born_at: number
    fork_commit: string
    parent: { instance?: string; gene?: string; commit?: string }
    repo: string
    upstream: string
  }
  copies: GeneMapCopy[]
  genes: GeneMapGene[]
  edges: GeneMapEdge[]
  stats: {
    copies: number
    genes: number
    links: number
    events: number
    made: number
    took: number
  }
  pool: string
  pool_ready: boolean
  note: string
}

/**
 * Манифест агента (реестр `agents/<slug>/agent.yaml`).
 *
 * Поля могут отсутствовать: манифест — это yaml, и старый агент мог быть
 * заведён без роли или области. Тогда окно показывает «—», а не врёт.
 */
export interface AgentManifest {
  slug: string
  title?: string
  role?: string
  repo?: string
  area?: string
  template?: string
  model?: string
  constitution?: string
  skills?: string[]
}

/** Заявка агента, уже сохранённая в его репозитории. */
export interface AgentRequest {
  path: string
  project: string
  size: number
}

/** Агент реестра + его заявки (ответ моста `agents.list`). */
export interface AgentRecord extends AgentManifest {
  requests?: AgentRequest[]
}

/** Локальная копия реестра: совпадает ли с GitHub (источник правды). */
export interface RegistryState {
  registry: string
  path: string
  cloned: boolean
  dirty: boolean
  files: string[]
  why: string
}

/** Снимок реестра агентов (ответ моста `agents.list`). */
export interface AgentsSnapshot {
  registry: string
  registry_path: string
  registry_cloned: boolean
  registry_state?: RegistryState
  workspace: string
  agents: AgentRecord[]
  templates: string[]
  digest?: string
}

/**
 * Состояние канала промтов КАРМАНА (ответ моста `karman.status`).
 *
 * Значения секрета здесь нет — только источник (`file` / `env` / `vault`).
 */
export interface KarmanChannel {
  has_url: boolean
  has_secret: boolean
  secret_source: string
  url_source: string
  room_token_source?: string
  http: number
  ok: boolean
  sections: string[]
  reason: string
}

/**
 * «Хранилище промтов» (заказ владельца 24.11): где лежат промты и планы —
 * в базе «МиниГена» или на внешнем ресурсе (Карман со своим хранилищем).
 */
export type PromptStoreKind = 'local' | 'karman'

/**
 * Что показывает вкладка: живые промты, архивные или и те и другие.
 *
 * ⚠️ Архив виден **отдельно**: в КАРМАНЕ архив = «сделано», и заданный по
 * ошибке промт должен быть виден и возвращаемым, а не исчезать из оборота.
 */
export type PromptsView = 'live' | 'archived' | 'all'

/** Запись хранилища: промт или план (план идёт рядом с промтом). */
export interface PromptRecord {
  id: string
  project: string
  title: string
  body: string
  kind: 'prompt' | 'plan'
  archived: boolean
  createdAt: string
  source: PromptStoreKind
  /** владелец пометил промт как «раздавать автоматически» */
  auto?: boolean
}

/** Место хранения — что окно показывает сверху вкладки. */
export interface PromptStoreInfo {
  kind: PromptStoreKind
  /** «в базе МиниГена» / «на внешнем ресурсе» */
  label: string
  /** адрес внешнего ресурса (пусто у локальной базы) */
  location: string
  ok: boolean
  reason: string
  sections: string[]
}

/** Область, которой можно отдать промт (раздел промта = проект области). */
export interface PromptTarget {
  slug: string
  title: string
  section: string
  /** в области уже есть живая сессия */
  busy: boolean
}

/** Снимок хранилища (ответ моста `prompts.list`). */
export interface PromptsSnapshot {
  store: PromptStoreInfo
  prompts: PromptRecord[]
  targets: PromptTarget[]
  /** автораздача без живого оператора включена ли */
  auto_dispatch: boolean
  /** какой вид показан (живые / архив / все) — ответ моста */
  view?: PromptsView
}

/**
 * Локальная база «МиниГена» (заказ владельца 24.11, промт #92).
 *
 * ⚠️ Схема базы **не привязана к версии программы**: данные лежат видами
 * (`kind`), а версия программы знает только, какие виды понимает. Чужой вид
 * не выбрасывается, а лежит в «неразобранном» — и уезжает в следующей
 * выгрузке.
 */
export interface DbStatus {
  ok: boolean
  /** где лежит файл базы */
  path: string
  /** версия схемы хранилища (не версия программы) */
  schema_version: number
  total: number
  counts_by_kind: Record<string, number>
  kinds_present: string[]
  /** виды, которые эта версия программы понимает */
  kinds_known: string[]
  /** как каждый известный вид называется для человека */
  kind_titles?: Record<string, string>
  /** виды, которых она не знает (лежат в неразобранном) */
  kinds_unknown: string[]
  unparsed: number
  format: string
  format_version: number
  error?: string
}

/** Запись базы — общий контейнер: вид, ключ, содержимое. */
export interface DbRecord {
  kind: string
  key: string
  payload: Record<string, unknown>
  version: number
  created_at: string
  updated_at: string
  deleted_at?: string | null
}

/** Выгрузка базы в один файл (ответ моста `db.export`). */
export interface DbExportResult {
  ok: boolean
  path: string
  total: number
  counts_by_kind: Record<string, number>
  checksum: string
  exported_at: string
  schema_version: number
  /** оператор отменил выбор файла */
  canceled?: boolean
  error?: string
}

/** Спорная запись при импорте — её решает оператор, а не программа. */
export interface DbConflict {
  /** «вид|ключ» — под этим идентификатором решение и принимается */
  id: string
  kind: string
  key: string
  title: string
  question: string
}

/** Разбор файла выгрузки (ответ моста `db.inspect`) — ничего не меняет. */
export interface DbImportPlan {
  ok: boolean
  path: string
  file?: {
    schema_version?: number
    total?: number
    counts_by_kind?: Record<string, number>
    exported_at?: string
  }
  version?: {
    ours?: number
    theirs?: number
    same?: boolean
    note?: string
  }
  counts?: {
    insert?: number
    same?: number
    conflict?: number
  }
  conflicts: DbConflict[]
  /** вопросы оператору: куда и как переносить спорные данные */
  questions: string[]
  unknown_kinds: string[]
  checksums_ok?: boolean
  error?: string
}

/** Отчёт об импорте (ответ моста `db.import`). */
export interface DbImportReport {
  ok: boolean
  path: string
  inserted: number
  same: number
  overwritten: number
  kept: number
  copied: number
  unparsed: number
  /** конфликты без решения оператора — их не тронули */
  unresolved: string[]
  questions: string[]
  why: string
  error?: string
}

/**
 * Живая сессия агента на машине (ответ моста `fleet.status`).
 *
 * ⚠️ «Живая» = рантайм занят: идёт ход или состояние `started`
 * (D-249 ⑤). Просто неархивная сессия с законченным ходом сюда не
 * попадает.
 */
export interface FleetSession {
  /** область (слаг) */
  area: string
  /** заголовок сессии (задача) */
  title: string
  /** id сессии */
  session_id: string
  /** состояние рантайма (`accepted`, `started`, …) */
  status: string
  /** с какого времени (секунды) */
  since: number
  /** вид сессии (`conversation` — обычный разговор) */
  kind: string
  /**
   * Рабочее дерево нитки (путь папки, в которой идёт работа).
   *
   * ⚠️ Промт КАРМАНА #477: это и есть «дерево» нитки — по нему видно, что
   * две нитки одного репозитория разведены (worktree + ветка + свой PR).
   */
  worktree?: string
  /** Ветка нитки в этом дереве (пусто — неизвестно). */
  branch?: string
}

/**
 * Проект круга флота и его состояние.
 *
 * ⚠️ Состав круга берётся из реестра владельца — это единственный
 * источник (§16.4). Состояние — словами: «работает», «ждёт», «готов»,
 * «место забронировано», «воркер упал».
 */
export interface FleetCircleItem {
  /** раздел КАРМАНА (имя проекта в круге) */
  section: string
  /** область, в которой работает проект */
  area: string
  /** приоритет владельца (0 — приоритета нет) */
  priority: number
  /** репозиторий проекта */
  repo: string
  /** базовая ветка */
  base_branch: string
  /**
   * Рабочая папка проекта на этой машине (из реестра круга).
   *
   * ⚠️ Промт КАРМАНА #477: по папке видно, где работает нитка — две нитки
   * одного репозитория в разных деревьях не мешают друг другу.
   */
  clone?: string
  /** авто-мерж разрешён владельцем */
  auto_merge: boolean
  /** состояние проекта (словами) */
  state: string
  /** pid воркера проекта (0 — воркера нет) */
  worker_pid: number
  /** номера живых промтов раздела (нет поля — корзина не прочитана) */
  prompts?: number[]
  /** заголовки живых промтов раздела (порядок — как у `prompts`) */
  prompts_titles?: string[]
  /**
   * Вердикт сторожа по **последней** сессии области — словами сторожа
   * («готова», «управляющий», …).
   *
   * ⚠️ Пусто — вердикта нет: классификация чужая, выдумывать её нельзя,
   * и окно покажет «—».
   */
  session_verdict?: string
  /** заметка владельца о проекте */
  note?: string
}

/** Воркер проекта круга: процесс на этой машине. */
export interface FleetWorker {
  /** раздел КАРМАНА */
  section: string
  /** pid процесса */
  pid: number
  /** жив ли процесс */
  alive: boolean
  /** с какого времени работает (секунды) */
  since: number
}

/** Управляющий или смотритель флота: pid и жив ли процесс. */
export interface FleetProcess {
  pid: number
  alive: boolean
}

/**
 * Снимок флота (ответ моста `fleet.status`).
 *
 * Потолок — общий на машину (D-266, D-267): `live` — живые сессии всех
 * областей, `free` — свободные места по правилу круга.
 */
export interface FleetSnapshot {
  /** потолок живых агентов на машине */
  cap: number
  /** сколько сессий живо */
  live: number
  /** сколько мест свободно */
  free: number
  /** живые сессии по областям */
  sessions: FleetSession[]
  /** круг флота: состав и состояние проектов */
  circle: FleetCircleItem[]
  /** воркеры проектов */
  workers: FleetWorker[]
  /** управляющий флотом */
  manager: FleetProcess
  /** смотритель флота */
  watcher: FleetProcess
  /** пояснения: что не прочиталось или чего не хватает мест */
  notes: string[]
  /** текущий ход круга (раздел; пусто — хода нет) */
  turn?: string
  /**
   * Сколько PR круга готовы к мержу.
   *
   * ⚠️ Поля **нет**, если очередь PR ещё не посчитана мостом: очередь — это
   * восемь вызовов `gh`, и вкладка «Флот» обновляется каждые десять секунд.
   * Лучше не показать число, чем показать пустое.
   */
  ready_to_merge?: number
}

/**
 * Проверка CI у PR: имя и состояние (словами).
 *
 * ⚠️ Словарь GitHub окну не известен — состояние приходит уже словами
 * («успешно», «провалено», «идёт», «ждёт»).
 */
export interface ReviewCheck {
  name: string
  status: string
}

/**
 * Открытый PR проекта круга — строка очереди «На проверку».
 *
 * ⚠️ Мерж и выкладка — решение владельца: кнопка «Слить» есть, но нажимает
 * её человек (и только для PR круга с зелёным CI). Кнопки «закрыть» нет.
 *
 * ⚠️ **Правда важнее «почти правды»** (промт КАРМАНА #392): у PR есть и
 * состояние (`state`), и состояние слияния (`merge_state`) — это разные
 * вещи, и путать их нельзя. «Слито» ≠ «можно слить».
 */
export interface ReviewItem {
  /** раздел КАРМАНА (проект круга) */
  project: string
  /** репозиторий (`owner/name`) */
  repo: string
  /** имя репозитория (часть после слэша) */
  name: string
  /** номер PR */
  number: number
  /** тема PR */
  title: string
  /** `MERGEABLE` / `CONFLICTING` / `UNKNOWN` */
  mergeable: string
  /** состояние PR: `OPEN` / `MERGED` / `CLOSED` */
  state?: string
  /** состояние PR словами: «открыт» / «слито» / «закрыт» */
  state_label?: string
  /** состояние слияния словами: «можно слить» / «конфликт» / «заблокировано» / … */
  merge_state?: string
  /** причина словами (пусто — слиянию ничего не мешает) */
  merge_reason?: string
  /** конфликтующие файлы (если их удалось посчитать локально) */
  conflict_files?: string[]
  /** когда создан (ISO) */
  created_at: string
  /** когда слит (ISO; пусто — не слит) */
  merged_at?: string
  /** ветка PR */
  head: string
  /** базовая ветка PR (`main`) */
  base?: string
  /** ссылка на PR */
  url?: string
  /** проверки CI */
  ci: ReviewCheck[]
  /** «зелёный» / «красный» / «нет проверок» / «ждёт» */
  ci_state: string
  /** есть ли в теле PR пометка «Промт КАРМАНА #N» */
  has_prompt: boolean
  /** номер промта КАРМАНА (0 — пометки нет) */
  prompt_id: number
  /** зелёный CI по выводу проверок **и** состояние слияния без препятствий */
  ready_to_merge: boolean
  /** почему не готов (пусто — готов) */
  ready_reason?: string
}

/**
 * Недавно слитый PR круга — для блока «Слито» (промт КАРМАНА #392).
 *
 * ⚠️ Слитый PR **уходит из очереди** (там он ждёт решения), но владелец
 * должен видеть, что он слит, а не гадать, куда он делся.
 */
export interface ReviewMerged {
  /** раздел КАРМАНА (проект круга) */
  project: string
  /** репозиторий (`owner/name`) */
  repo: string
  /** имя репозитория */
  name: string
  /** номер PR */
  number: number
  /** тема PR */
  title: string
  /** состояние PR (`MERGED`) */
  state?: string
  /** состояние словами («слито») */
  state_label?: string
  /** когда слит (ISO) */
  merged_at: string
  /** ветка PR */
  head?: string
  /** ссылка на PR */
  url?: string
}

/** Проект, который не прочитан: репозиторий недоступен или `gh` сорвался. */
export interface ReviewUnreadable {
  project: string
  repo: string
  /** причина словами */
  reason: string
}

/**
 * Очередь открытых PR круга (ответ моста `review.queue`).
 *
 * ⚠️ Команда читает GitHub: ни закрытия, ни деплоя. Мерж — отдельная
 * команда (`review.merge`), и её зовёт **владелец кнопкой**.
 */
export interface ReviewQueue {
  /** открытые PR (готовые к мержу — сверху) */
  items: ReviewItem[]
  /** недавно слитые PR круга («слито», а не исчезли молча) */
  merged?: ReviewMerged[]
  /** проекты, которые не прочитан (с причиной) */
  unreadable: ReviewUnreadable[]
  /** всего открытых PR */
  total: number
  /** сколько готовых к мержу */
  ready: number
  /** пояснения моста */
  notes?: string[]
  /** когда снимок посчитан (epoch, секунды) */
  at?: number
  /** сколько секунд снимку (окно показывает свежесть) */
  age?: number
  /** мост обновляет снимок прямо сейчас */
  refreshing?: boolean
}

/**
 * Ответ моста `review.merge` — слияние PR по кнопке владельца.
 *
 * ⚠️ Мерж — решение владельца: программа проверяет и отказывает с причиной,
 * но ничего не мёржит сама.
 */
export interface ReviewMergeResult {
  /** удалось ли */
  ok: boolean
  /** слит ли PR */
  merged: boolean
  /** причина отказа (пусто — слито) */
  error?: string
  /** исходный текст GitHub (деталь, а не причина) */
  detail?: string
  /** конфликтующие файлы (если мост смог посчитать) */
  conflict_files?: string[]
  /** сведения о PR (для ссылки после мержа) */
  pr?: {
    repo: string
    number: number
    title?: string
    url?: string
  }
}

/**
 * Вопрос владельца (вкладка «Вопросы»).
 *
 * ⚠️ Вопросы лежат в файле на машине владельца: чего в файле нет — того на
 * экране нет.
 */
export interface OwnerQuestion {
  /** идентификатор вопроса */
  id: string
  /** заголовок */
  title: string
  /** текст вопроса */
  text: string
  /** варианты ответа */
  options: string[]
  /** `open` / `answered` */
  state: string
  /** выбранный ответ (пусто — не отвечен) */
  answer: string
  /** когда отвечено (ISO, московское время) */
  answered_at: string
}

/** Ответ моста `questions.list` — список вопросов и причина (если есть). */
export interface OwnerQuestionsSnapshot {
  /** вопросы (открытые и решённые) */
  questions: OwnerQuestion[]
  /** причина, если файл не прочитан (пусто — всё в порядке) */
  note?: string
}

/** Ответ моста `questions.answer` — записан ли ответ и почему нет. */
export interface OwnerQuestionAnswer {
  /** записан ли ответ */
  ok: boolean
  /** вопрос после ответа */
  question?: OwnerQuestion
  /** причина отказа (пусто — ответ записан) */
  error?: string
}

/**
 * Снимок машины (ответ моста `machine.status`).
 *
 * Заказ владельца (30.11): «нагрузку на комп бы где-то показывать, кто чем
 * грузит комп, какие агенты грузят и на сколько… сарафан можно показать
 * насколько грузит… реально крутятся и работают там у него агенты или так просто
 * на бумажке написано что есть».
 *
 * ⚠️ Всё — только чтение: мост ничего не останавливает и не запускает.
 */

/** Процесс машины — строка «кто грузит». */
export interface MachineProcess {
  /** имя процесса */
  name: string
  /** pid */
  pid: number
  /** CPU, процентов (мгновенно) */
  cpu: number
  /** память, МБ */
  ram_mb: number
  /** командная строка (обрезанная) */
  cmd: string
}

/** Область (десктоп агента) и её вклад в нагрузку. */
export interface MachineAreaLoad {
  /** область (`p-trener`) */
  area: string
  /** сколько процессов области */
  procs: number
  /** память области, МБ */
  ram_mb: number
  /** CPU области, процентов */
  cpu: number
}

/** Нагрузка машины целиком. */
export interface MachineLoad {
  /** загрузка процессора, процентов */
  cpu_percent: number
  /** вся память, МБ */
  ram_total_mb: number
  /** свободная память, МБ */
  ram_free_mb: number
  /** процессы по убыванию нагрузки */
  top: MachineProcess[]
  /** области по убыванию памяти */
  by_area: MachineAreaLoad[]
  /**
   * Сбор прошёл ли.
   *
   * ⚠️ `false` — данных нет (сбор не отработал): показывать нули молча нельзя,
   * это выглядит как «машина не грузится».
   */
  known: boolean
}

/** Юнит стека Сарафана. */
export interface MachineUnit {
  /** имя юнита («celery worker») */
  name: string
  /** жив ли процесс */
  alive: boolean
  /** pid (0 — процесса нет) */
  pid: number
  /** CPU, процентов */
  cpu: number
  /** память, МБ */
  ram_mb: number
  /** подробность: командная строка или «слушает 8000» */
  detail: string
}

/** Живой агент машины. */
export interface MachineAgent {
  /** область (`p-sarafan`) */
  area: string
  /** кто заведует областью («круг флота: trener», «смена Сарафана») */
  owner: string
  /** заголовок сессии — что агент делает */
  title: string
  /** состояние сессии */
  status: string
  /** проект из круга флота? */
  circle: boolean
}

/** Снимок машины целиком. */
export interface MachineSnapshot {
  /** нагрузка: процессор, память, кто чем грузит */
  load: MachineLoad
  /** стек Сарафана: юниты и его агенты */
  sarafan: {
    units: MachineUnit[]
    agents: MachineAgent[]
  }
  /** все живые агенты машины — одна правда */
  agents: MachineAgent[]
  /** область → проект круга */
  circle_areas: Record<string, string>
}

/**
 * «Сутки»: кто работал и обслуживался за прошедшие сутки, а кто молчал
 * (промт КАРМАНА #432).
 *
 * ⚠️ **Каждая строка знает, откуда она.** Свой список «кто работал» в программе
 * не заводится: сводка собирается из существующих механизмов (база рантайма
 * области, журнал демонов, состояние сторожа, реестр круга, промты КАРМАНА),
 * и в строке видно, из какого источника она пришла.
 */

/** Задание (промт КАРМАНА), извлечённое из заголовка сессии. */
export interface DayTask {
  /** номер промта КАРМАНА (0 — номера в заголовке нет) */
  promptId: number
  /** проект (раздел) — из заголовка сессии или раздел области */
  project: string
  /** короткое название — из заголовка сессии, без домысливания */
  title: string
  /** полоса (0 — в заголовке нет) */
  lane: number
  /** с какого времени (мс) */
  fromMs: number
  /** по какое время (мс) */
  toMs: number
  /** откуда строка (источник) */
  source: string
}

/** Обслуживание агента за окно. */
export interface DayService {
  /** вход лечился (лечащий смотрел за областью) */
  login: boolean
  /** сеть обслуживалась (сетевой сторож) */
  network: boolean
  /** сторож видел сессию */
  watcher: boolean
  /**
   * Сторож в области **не действует по правилу** — нитками флотного круга
   * ведёт Управляющий флотом (запрет второй водителя, D-249).
   *
   * ⚠️ Флаг, а не догадка по словам заметки: правило одно, и оно **из
   * ядра**. У флотных областей сторож действует по этому правилу и когда
   * нашёл сессию, и когда не нашёл (промт КАРМАНА #444).
   */
  watcherRule?: boolean
  /** чем подтверждено — словами, со ссылкой на источник */
  notes: string[]
}

/** Строка агента (области) в сводке за окно. */
export interface DayAgent {
  /** слаг области */
  slug: string
  /** название области */
  title: string
  /** раздел КАРМАНА */
  section: string
  /** работал ли за окно */
  worked: boolean
  /** с какого времени работал (мс; 0 — не работал) */
  fromMs: number
  /** по какое время работал (мс; 0 — не работал) */
  toMs: number
  /** сколько сессий за окно */
  sessions: number
  /** живая сессия сейчас */
  live: boolean
  /** какие задания выполнял */
  tasks: DayTask[]
  /** обслуживался ли */
  served: DayService
  /** откуда строка */
  source: string
  /** почему молчал (если молчал) */
  reason: string
}

/** «Молчал»: агент без сессий за окно. */
export interface DaySilent {
  slug: string
  title: string
  section: string
  /** причина молчания — словами */
  reason: string
  source: string
}

/** «Не обслуживался»: проект, чьё задание не взяли. */
export interface DayUnserved {
  section: string
  title: string
  /** причина — словами («промт #NNN не взят») */
  reason: string
  source: string
}

/**
 * «Не под надзором»: раздел, за которым **никто не следит**.
 *
 * ⚠️ Это **не** «не обслуживался»: ни смена, ни круг флота за таким
 * разделом не стоят, поэтому задания там лежат невзятыми и ждут владельца.
 * В списке «проекты не обслуживались» такие разделы выглядели бы браком
 * обслуживания (промт КАРМАНА #444).
 */
export interface DayUnwatched {
  section: string
  title: string
  /** причина — словами: «не под надзором …» + прежняя причина */
  reason: string
  source: string
}

/** Источник сводки: откуда взята та или иная часть. */
export interface DaySource {
  /** короткий идентификатор источника */
  id: string
  /** название источника словами */
  label: string
  /** читался ли источник */
  ok: boolean
  /** если не читался — почему (словами) */
  why: string
}

/** Снимок «суток» — ответ моста `day.summary`. */
export interface DaySnapshot {
  /** окно: с какого по какое время и какой ширины */
  window: { fromMs: number; toMs: number; hours: number }
  /** агенты — одна строка на область */
  agents: DayAgent[]
  /** «молчали» — агенты без сессий за окно */
  silent: DaySilent[]
  /** «не обслуживались» — проекты */
  unserved: DayUnserved[]
  /**
   * «не под надзором» — разделы, за которыми никто не следит.
   *
   * ⚠️ Отдельный список (промт КАРМАНА #444): там лежат невзятые задания,
   * которые ждут владельца, — это не брак обслуживания. Список «не
   * обслуживались» остаётся для проектов, за которыми надзор **есть**.
   */
  unwatched?: DayUnwatched[]
  /** пояснения: где источник молчит и почему */
  notes: string[]
  /** момент снятия сводки (мс) */
  takenAtMs: number
  /** источники сводки */
  sources: DaySource[]
  /**
   * Обновляется ли сводка прямо сейчас (мост считает её в фоне).
   *
   * ⚠️ Мост обслуживает окно построчно: сбор (а канал КАРМАНА — это сеть)
   * заморозил бы всё окно. Поэтому окно получает последний снимок сразу, а
   * обновление идёт в фоне — про это владелец должен знать.
   */
  refreshing?: boolean
  /** сколько секунд снимку (для подписи «обновлено N с назад») */
  ageSeconds?: number
}

/**
 * ТИК-ТАК — круглосуточный планировщик работы агентов (решение D-274).
 *
 * ⚠️ Цели и промты — в **настройках программы** (`tickTargets`), а не в
 * базе: их правка — дело живого планировщика, и она должна быть видна
 * сразу. Журнал тиков — в базе программы новым видом (`kind`).
 */

/** Одна цель планировщика: область + интервал + промт. */
export interface TickTarget {
  /** имя цели — как её называют в журнале и в инструментах */
  name: string
  /** область (слаг), чьи сессии будит цель */
  area: string
  /** интервал словами: «10m», «1h», «1d» */
  interval: string
  /** интервал в секундах */
  intervalSec: number
  /** подпись интервала для окна */
  intervalLabel: string
  /** включена ли цель */
  enabled: boolean
  /** промт: что агент получает, когда его будит */
  message: string
  /** тихие часы («02:00-06:00») — пусто, если их нет */
  quietHours?: string
  /** лимит вызовов в час */
  maxPerHour?: number
  /** джиттер (секунды) */
  jitterSec?: number
}

/** Настройки ТИК-ТАК — ответ моста `tick.get`. */
export interface TickSettings {
  ok?: boolean
  error?: string
  /** включена ли сама служба */
  enabled: boolean
  /** подстраивает ли планировщик частоту под нагрузку */
  adaptive: boolean
  /** как часто планировщик делает проход (секунды) */
  intervalSec: number
  /** цели */
  targets: TickTarget[]
  /** пороги адаптации */
  thresholds: {
    /** % CPU, выше — будим реже */
    cpuHigh: number
    /** свободная память (МБ), ниже — будим реже */
    ramLowMb: number
    /** свободные места флота, ниже — будим реже */
    minFreePlaces: number
  }
}

/** Пульс службы: жив планировщик или молчит. */
export interface TickService {
  /** «жив» / «молчит» / «не работал» */
  state: string
  alive: boolean
  /** когда был пульс (словами) */
  at: string
  /** сколько секунд назад был пульс */
  ageSeconds: number
  pid: number
  /** цели, которые были в пульсе */
  targets: string[]
}

/** План адаптации: чем служба подстроилась под нагрузку. */
export interface TickPlan {
  /** «обычный» / «осторожный» */
  mode: string
  /** во сколько раз реже будим */
  factor: number
  /** сколько целей за проход (0 — без ограничения) */
  maxTargets: number
  /** причина словами: «частота снижена: мало памяти» */
  why: string
  cpu?: number
  ramFreeMb?: number
  free?: number
}

/** Запись журнала тиков (вид `tick` в базе программы). */
export interface TickJournalEntry {
  key: string
  at: string
  target: string
  area: string
  /** «sent» / «skipped» / «error» */
  action: string
  why: string
  sent: boolean
  plan?: string
  planWhy?: string
}

/** Заметка накопленного опыта (вид `tick-experience` в базе программы). */
export interface TickExperienceNote {
  key: string
  at: string
  text: string
  target: string
  /** «сработало» / «не сработало» */
  outcome: string
}

/** Состояние службы — ответ моста `tick.status`. */
export interface TickStatus {
  ok?: boolean
  error?: string
  enabled: boolean
  adaptive: boolean
  service: TickService
  plan: TickPlan
  journal: TickJournalEntry[]
  experience: TickExperienceNote[]
}

/** Разбор одного прохода — ответ моста `tick.run`. */
export interface TickRunResult {
  ok?: boolean
  error?: string
  /** кого разбудили */
  sent: string[]
  /** кого не разбудили и почему */
  skipped: string[][]
  errors: number
  plan?: TickPlan
  why?: string
}

/**
 * Запись в корзине промтов раздела.
 *
 * Заказ владельца (02.12.2026): «я ничего этого не вижу и не в курне, что это
 * работает» — корзины разделов машины должны быть видны в окне программы.
 */
export interface BasketEntry {
  id: number
  title: string
  created_at?: string
  /** запись ещё не объявлена владельцу */
  new?: boolean
  /** автозапись сервера проекта («Критическое событие: …») */
  critical?: boolean
}

/** Корзина одного раздела промтов. */
export interface BasketSection {
  section: string
  entries: BasketEntry[]
  /** почему раздел не прочитан (пусто — прочитан) */
  error: string
  /** сколько записей ещё не объявлено владельцу */
  new_count: number
}

/** Ответ моста `baskets.snapshot`. */
export interface BasketsSnapshot {
  ok?: boolean
  error?: string
  sections: BasketSection[]
  new_total: number
  sections_count?: number
}
