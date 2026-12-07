import type {
  AgentDeletePlan,
  AgentDeleteResult,
  AgentChat,
  Area,
  AgentsSnapshot,
  BasketsSnapshot,
  ChatAttachment,
  ChatMessage,
  ChatReply,
  PendingAction,
  CloneStatus,
  CopyFirstRunSnapshot,
  CopyMode,
  CopyTokenCheck,
  CopyTokenIssue,
  CopyTokenRequest,
  CopyTokenStatus,
  DaemonStatus,
  DaySnapshot,
  DbExportResult,
  DbImportPlan,
  DbImportReport,
  DbStatus,
  DesktopSendResult,
  DesktopSnapshot,
  FleetSnapshot,
  GeneActionResult,
  GeneMap,
  GeneRecord,
  GeneSuggestions,
  InstallGuide,
  JournalLine,
  KarmanChannel,
  LineageInfo,
  MachineSnapshot,
  ModelCatalog,
  NetworkState,
  OwnerQuestionAnswer,
  OwnerQuestionsSnapshot,
  OwnerService,
  OwnerSwitchResult,
  ProgramVersion,
  PromptsSnapshot,
  PromptsView,
  ReviewMergeResult,
  ReviewQueue,
  Settings,
  Snapshot,
  Stats,
  TickRunResult,
  TickSettings,
  TickStatus,
  UpdateAvailable,
  UpdateState
} from '@shared/types'

declare global {
  interface Window {
    minigen: {
      call(cmd: string, args?: Record<string, unknown>): Promise<unknown>
      openExternal(path: string): Promise<boolean>
      copyText(text: string): Promise<boolean>
      saveText(name: string, content: string): Promise<{ ok: boolean; path: string; error?: string }>
      /** выбрать файлы для чата (диалог в главном процессе) */
      pickFiles(): Promise<{ path: string; name: string; size: number }[]>
      /** настоящий путь перетащенного файла (пусто — не удалось) */
      getPathForFile(file: File): string
      relaunch(): Promise<boolean>
      buildInfo(): Promise<{ commit: string }>
      bridgeStatus(): Promise<{ alive: boolean; message: string }>
      smoke: { csv: string }
      onEvent(handler: (event: { kind: string; message: string; alive: boolean }) => void): () => void
    }
  }
}

/** Тонкая обёртка над мостом: типизированные вызовы и понятные ошибки. */
async function call<T>(cmd: string, args: Record<string, unknown> = {}): Promise<T> {
  const data = await window.minigen.call(cmd, args)
  return data as T
}

export const api = {
  snapshot: () => call<Snapshot>('state.snapshot'),
  areas: () => call<{ areas: Area[] }>('areas.list', { sessions: true }),
  areaState: (slug: string) => call<Area>('areas.state', { slug }),
  points: (slugs?: string[]) => call<{ points: Record<string, unknown>; pending: string[] }>(
    'areas.points',
    slugs ? { slugs } : {}
  ),
  // ⚠️ Промт КАРМАНА #182: выключить автомат аккаунтов **нечем** — ручного
  // режима в «МиниГене» больше нет, колонка «Режим» убрана из окна. Поэтому
  // в окне и нет вызова, который переключал бы режим обслуживания области.
  // Переключатель «водитель проекта»: кто водит сессиями области
  // («Управляющий» / «автомат» / «никто» / «по правилу») — промт #174.
  setDriver: (slug: string, driver: string) =>
    call<{ ok: boolean; error?: string; driver?: string; title?: string }>(
      'areas.set_driver',
      { slug, driver }
    ),
  start: (slug: string) => call<{ ok: boolean; error?: string }>('areas.start', { slug }),
  stop: (slug: string) => call<{ ok: boolean; error?: string }>('areas.stop', { slug }),
  restart: (slug: string) => call<{ ok: boolean; error?: string }>('areas.restart', { slug }),
  relogin: (slug: string) => call<{ ok: boolean; error?: string }>('areas.relogin', { slug }),
  createArea: (payload: Record<string, unknown>) =>
    call<{ ok: boolean; error?: string; slug?: string }>('areas.create', payload),
  /**
   * Удалить агента целиком (промт КАРМАНА #208).
   *
   * Два шага: без `confirm` мост отдаёт **план** (что исчезнет и что с
   * синхронизацией с GitHub), с `confirm: true` — удаляет.
   */
  deleteAgentPlan: (slug: string) => call<AgentDeletePlan>('areas.delete_agent', { slug }),
  deleteAgent: (slug: string) =>
    call<AgentDeleteResult>('areas.delete_agent', { slug, confirm: true }),
  /**
   * Пересобрать список областей по машине (после потери локального
   * конфига): конфиг, его копия, каталоги данных и реестр агентов.
   */
  areasRebuild: () =>
    call<{ ok: boolean; error?: string; areas?: number; added?: string[] }>('areas.rebuild'),
  sessions: (slug: string) => call<{ sessions: unknown[] }>('sessions.list', { slug }),
  /**
   * Переписка нитки **вне программы**: сообщения сессии области
   * (промт КАРМАНА #477 — «у нитки вне программы история уже читается мостом»).
   */
  sessionsRead: (slug: string, sessionId: string, last = 50) =>
    call<{ session_id?: string; title?: string; messages?: { role: string; text: string; at?: number }[] }>(
      'sessions.read',
      { slug, session_id: sessionId, last }
    ),
  /**
   * Закрыть сессию нитки — беседа закрывается **вместе с сессией**
   * (промт КАРМАНА #477, п. 4).
   */
  sessionsClose: (slug: string, sessionId: string) =>
    call<{ ok?: boolean; error?: string }>('sessions.close', {
      slug,
      session_id: sessionId
    }),
  networkCheck: () => call<NetworkState>('network.check'),
  // ── живой десктоп владельца (промт КАРМАНА #511) ────────────────────────
  /**
   * Найти уже запущенный MiniMax Code: его области, десктопы и сессии.
   *
   * ⚠️ Никакой настройки со стороны владельца: программа сама смотрит
   * каталоги данных областей и процессы MiniMax Code.
   */
  desktopDiscover: () => call<DesktopSnapshot>('desktop.discover'),
  /** Переписка живой сессии (по ключу области — и для области вне реестра). */
  desktopRead: (area: string, sessionId: string, last = 50) =>
    call<{ session_id?: string; title?: string; area?: string;
            messages?: { role: string; text: string; at?: number }[] }>(
      'desktop.read',
      { area, session_id: sessionId, last }
    ),
  /**
   * Послать команду в живую сессию (десктопа владельца или свою).
   *
   * ⚠️ Отправка идёт **в фоне**: мост отвечает сразу, а итог окно спрашивает
   * по `desktopSendResult`.
   */
  desktopSend: (area: string, sessionId: string, text: string, forceClosed = false) =>
    call<DesktopSendResult>('desktop.send', {
      area,
      session_id: sessionId,
      text,
      force_closed: forceClosed
    }),
  /** Итог отправки в живую сессию. */
  desktopSendResult: (token: string) =>
    call<DesktopSendResult>('desktop.send_result', { token }),
  /** Сменить аккаунт MiniMax для области (пул токенов КАРМАНА). */
  desktopSwitchAccount: (area: string) =>
    call<{
      ok?: boolean
      code?: number
      why?: string
      log?: string
      error?: string
      /** Откуда взят аккаунт: «пул КАРМАНА» или «своя ротация». */
      source?: string
      /** Эпоха входа не сменилась ⇒ десктоп подхватит новый вход сам. */
      seamless?: boolean
      restart_needed?: boolean
    }>('desktop.switch_account', { area }),
  journal: (params: { limit?: number; contains?: string; tag?: string }) =>
    call<{ lines: JournalLine[]; path: string }>('journal.read', params),
  stats: (days: number) => call<Stats>('stats.summary', { days }),
  settings: () => call<Settings>('settings.get'),
  saveSettings: (patch: Partial<Settings>) => call<Settings>('settings.set', patch),
  // ⚠️ `chat` — ключ чата: пусто («Управляющий»), `agent:<слаг>` — агент,
  // запущенный внутри «МиниГена» (заказ владельца 28.11). У каждого чата
  // своя переписка и своё ожидающее подтверждение.
  chatSend: (text: string, attachments?: ChatAttachment[], chat?: string) =>
    call<ChatReply>('chat.send', chat ? { text, attachments, chat } : { text, attachments }),
  chatConfirm: (approved: boolean, chat?: string) =>
    call<ChatReply>('chat.confirm', chat ? { approved, chat } : { approved }),
  // История чата с диска машины: переписка не теряется при перезапуске окна.
  chatHistory: (chat?: string) =>
    call<{ messages: ChatMessage[]; path?: string }>('chat.history', chat ? { chat } : {}),
  // Ожидающее подтверждение опасного действия: переживает перезапуск окна
  // (промт #129) — иначе вопрос владельцу исчезает молча.
  chatPending: (chat?: string) =>
    call<{ pending?: PendingAction; restored?: boolean }>('chat.pending', chat ? { chat } : {}),
  chatReset: (chat?: string) => call<{ ok: boolean }>('chat.reset', chat ? { chat } : {}),
  daemonsStatus: () => call<DaemonStatus>('daemons.status'),
  // ── обслуживание главного десктопа (заказ владельца 07.12.2026) ───────────
  // Кто ведёт ротацию главного десктопа: полная версия или лайт-версия.
  ownerStatus: () => call<OwnerService>('owner.status'),
  ownerSwitch: (owner: 'lite' | 'full') =>
    call<OwnerSwitchResult>('owner.switch', { owner }),
  programVersion: () => call<ProgramVersion>('program.version'),
  lineageShow: () => call<{ lineage: LineageInfo }>('lineage.show'),
  mapShow: () => call<GeneMap>('map.show'),
  modelCatalog: (area?: string) => call<ModelCatalog>('model.catalog', area ? { area } : {}),
  modelApply: (args: { model?: string; modelContext?: number; modelEffort?: string; areas?: string[] }) =>
    call<{ applied: unknown[]; failed: unknown[]; changed: number; error?: string }>(
      'model.apply',
      args
    ),
  daemonsStart: (name?: string) => call<unknown>('daemons.start', name ? { name } : {}),
  daemonsStop: (name?: string) => call<unknown>('daemons.stop', name ? { name } : {}),
  daemonsRestart: (name?: string) => call<unknown>('daemons.restart', name ? { name } : {}),
  updateStatus: () => call<UpdateState>('update.status'),
  updateCheck: () => call<UpdateAvailable>('update.check'),
  updateStart: () => call<{ ok: boolean; why?: string; error?: string }>('update.start'),
  openFolder: (path: string) => call<{ ok: boolean; error?: string }>('app.open_folder', { path }),
  // ── агенты «МиниГена» (вкладка «Агенты», 25.11) ─────────────────────────
  agentsList: () => call<AgentsSnapshot>('agents.list'),
  // ── агенты, запущенные **внутри** «МиниГена» (заказ владельца 28.11) ──
  /** Кто запущен в окне: агенты, их чаты и ожидающие вопросы. */
  agentsChats: () => call<{ chats: AgentChat[] }>('agents.chats'),
  /** Запустить агента внутри «МиниГена»: чат с ним — в своей вкладке. */
  agentsChatOpen: (slug: string) =>
    call<{ ok?: boolean; error?: string; key?: string; title?: string; area?: string;
            repo?: string; why?: string }>('agents.chat.open', { slug }),
  /** Остановить агента внутри «МиниГена» (переписка остаётся). */
  agentsChatStop: (slug: string) =>
    call<{ ok?: boolean; removed?: boolean; error?: string; mode?: string }>('agents.chat.stop', { slug }),
  // ── режим запуска агента (промт КАРМАНА #283) ────────────────────────────
  /** Режимы запуска: список, режим по умолчанию, режим области. */
  agentsLaunchModes: (slug: string) =>
    call<{ modes: { value: string; title: string }[]; default: string;
            default_title: string; area: string; area_title: string;
            effective: string }>('agents.launch.modes', { slug }),
  /** Записать режим запуска области (машинный конфиг областей). */
  agentsLaunchSetMode: (slug: string, mode: string) =>
    call<{ ok?: boolean; error?: string; launch?: string; title?: string }>(
      'agents.launch.set_mode', { slug, mode }),
  /** Записать режим запуска по умолчанию (машинная настройка). */
  agentsLaunchSetDefault: (mode: string) =>
    call<{ ok?: boolean; error?: string; mode?: string; title?: string }>(
      'agents.launch.set_default', { mode }),
  /** Перевести агента в другой режим и запустить в нём. */
  agentsLaunchApply: (slug: string, mode: string, text?: string) =>
    call<{ ok?: boolean; error?: string; mode?: string; title?: string;
            previous?: string; previous_title?: string; key?: string }>(
      'agents.launch.apply', { slug, mode, text: text ?? '' }),
  /** Перезапустить сессию агента — работа продолжится с того же места. */
  agentsChatRestart: (slug: string) =>
    call<{ ok?: boolean; error?: string; key?: string; slug?: string;
            mode?: string; messages?: number }>('agents.chat.restart', { slug }),
  /** Архивировать сессию рантайма агента (переписка остаётся). */
  agentsChatArchive: (slug: string, sessionId?: string) =>
    call<{ ok?: boolean; error?: string; slug?: string; session_id?: string;
            why?: string }>('agents.chat.archive', { slug, session_id: sessionId ?? '' }),
  agentsApply: async (slug: string) => {
    const result = await call<{ ok: boolean; error?: string; area?: string; skills_installed?: string[] }>(
      'agents.apply',
      { slug }
    )
    if (result?.error) throw new Error(result.error)
    return result
  },
  agentsCreate: async (draft: { slug: string; title: string; role: string }) => {
    const result = await call<{ ok: boolean; error?: string; repo?: string; area?: string }>(
      'agents.create',
      { slug: draft.slug, title: draft.title, role: draft.role }
    )
    if (result?.error) throw new Error(result.error)
    return result
  },
  agentsRegistryRestore: async () => {
    const result = await call<{ ok: boolean; error?: string; before?: string[]; after?: string[] }>(
      'agents.registry_restore',
      {}
    )
    if (result?.error) throw new Error(result.error)
    return result
  },
  karmanStatus: () => call<KarmanChannel>('karman.status'),
  // ── «Флот» (заказ владельца 30.11: «где мне смотреть, какие агенты
  //    запущены и работают?») ────────────────────────────────────────────
  /** Состояние флота: живые агенты, круг проектов и свободные места. */
  fleetStatus: () => call<FleetSnapshot>('fleet.status'),
  // ── «На проверку» (очередь готовых PR круга, 30.11) ──────────────────────
  /**
   * Открытые PR проектов круга — чтение.
   *
   * ⚠️ Мерж и выкладка — решение владельца: команда ничего не сливает и не
   * закрывает.
   *
   * ⚠️ `force` — пересчитать снимок сейчас (кнопка «Обновить»): мост по
   * умолчанию отдаёт последний снимок, а обновление идёт у него в фоне.
   */
  reviewQueue: (force = false) => call<ReviewQueue>('review.queue', { force }),
  /**
   * Слить PR круга — **по кнопке владельца** (вкладка «На проверку»).
   *
   * ⚠️ Проверки делает мост: PR из круга, PR открыт, проверки CI зелёные.
   * Мерж — squash, без `--admin` и без `--delete-branch`.
   */
  reviewMerge: (repo: string, number: number) =>
    call<ReviewMergeResult>('review.merge', { repo, number }),
  // ── «Вопросы» (вкладка «Вопросы», 30.11) ─────────────────────────────────
  /** Открытые и решённые вопросы владельца (файл на машине). */
  questionsList: () => call<OwnerQuestionsSnapshot>('questions.list'),
  /**
   * Ответить на вопрос: ответ — **ровно один** из вариантов, иначе мост
   * откажет с причиной, а файл не тронет.
   */
  questionsAnswer: (id: string, answer: string) =>
    call<OwnerQuestionAnswer>('questions.answer', { id, answer }),
  // ── «Машина» (нагрузка, стек Сарафана, все живые агенты — 30.11) ────────
  /** Нагрузка машины, кто чем грузит, стек Сарафана и все живые агенты. */
  machineStatus: () => call<MachineSnapshot>('machine.status'),
  // ── «Сутки» (кто работал и обслуживался за прошедшие сутки — #432) ────────
  /**
   * Сводка за окно: кто работал, а кто молчал; какие проекты не обслуживались.
   *
   * ⚠️ `hours` — ширина окна (24 = сутки по умолчанию); `force` — пересчитать
   * снимок сейчас (кнопка «Обновить»): мост по умолчанию отдаёт последний
   * снимок, а обновление идёт у него в фоне.
   */
  daySummary: (hours = 24, force = false) =>
    call<DaySnapshot>('day.summary', { hours, force }),
  // ── ТИК-ТАК: круглосуточный планировщик работы агентов (решение D-274) ──
  /** Настройки планировщика: цели, промты, интервалы, пороги адаптации. */
  tickGet: () => call<TickSettings>('tick.get'),
  /**
   * Поменять планировщика: промт цели, её интервал, вкл/выкл цели, режим
   * адаптации и пороги.
   *
   * ⚠️ Главный переключатель службы — **решение владельца**: он живёт в
   * отдельной команде `tick.enable`, и отсюда недоступен.
   */
  tickSet: (patch: {
    target?: string
    message?: string
    interval?: string
    targetEnabled?: boolean
    adaptive?: boolean
    intervalSec?: number
    cpuHigh?: number
    ramLowMb?: number
    minFreePlaces?: number
  }) => call<TickSettings>('tick.set', patch),
  /** Включить или выключить саму службу (решение владельца). */
  tickEnable: (on: boolean) => call<TickSettings>('tick.enable', { on }),
  /** Проход планировщика сейчас (кнопка «Проход сейчас»). */
  tickRun: () => call<TickRunResult>('tick.run', {}),
  /** Состояние службы: пульс, решение адаптации, журнал тиков, опыт. */
  tickStatus: () => call<TickStatus>('tick.status'),
  /** Записать заметку об опыте (что сработало, а что нет). */
  tickExperienceAdd: (text: string, target = '', outcome = '') =>
    call<{ ok?: boolean; error?: string }>('tick.experience', {
      action: 'add',
      text,
      target,
      outcome
    }),
  // ── «Хранилище промтов» (вкладка «Промты», 25.11) ────────────────────────
  promptsList: (project?: string, view?: PromptsView) =>
    call<PromptsSnapshot>('prompts.list', {      ...(project ? { project } : {}),
      ...(view ? { view } : {})
    }),
  promptsSave: (payload: { project: string; title: string; body: string }) =>
    call<{ ok: boolean; error?: string; id?: string }>('prompts.save', payload),
  promptsArchive: (payload: { id: string; project?: string; archived?: boolean }) =>
    call<{ ok: boolean; error?: string }>('prompts.archive', payload),
  promptsMark: (payload: { id: string; project?: string; auto: boolean }) =>
    call<{ ok: boolean; error?: string }>('prompts.mark', payload),
  promptsDispatch: (payload: { id: string; project?: string; area: string }) =>
    call<{ ok: boolean; error?: string; why?: string }>('prompts.dispatch', payload),
  // ⚠️ Корзины разделов машины: что в них лежит и что пришло (02.12.2026).
  baskets: () => call<BasketsSnapshot>('baskets.snapshot'),
  // ── копия: режимы, первый запуск, обмен наработками (25.11, #131) ────────
  cloneStatus: () => call<CloneStatus>('clone.status'),
  cloneSetup: (args: { mode?: CopyMode; upstream?: string; pool?: string; private?: boolean }) =>
    call<GeneActionResult & { steps?: unknown[] }>('clone.setup', args),
  cloneSync: () =>
    call<{ ok: boolean; why?: string; steps?: { what: string; ok: boolean; why?: string }[] }>(
      'clone.sync'
    ),
  genesList: () => call<{ genes: GeneRecord[] }>('genes.list'),
  genesRead: (gene: string) =>
    call<{ manifest?: Record<string, unknown>; notes?: string; patch?: string; error?: string }>(
      'genes.read',
      { gene }
    ),
  genesPublish: (payload: { title: string; summary?: string; notes?: string }) =>
    call<GeneActionResult>('genes.publish', payload),
  /**
   * Опубликовать **обновление программы** как ген (обмен по модели бактерий:
   * копии живут отдельно, а новую версию получают геном).
   */
  genesPublishUpdate: (payload: { title?: string; notes?: string; from_commit?: string }) =>
    call<GeneActionResult>('genes.publish_update', payload),
  genesAdopt: (gene: string, title?: string, allowAppearance?: boolean) =>
    call<GeneActionResult>('genes.adopt', {
      gene,
      ...(title ? { title } : {}),
      ...(allowAppearance ? { allow_appearance: true } : {})
    }),
  genesSuggest: () => call<GeneSuggestions>('genes.suggest'),
  genesExport: (path?: string) =>
    call<GeneActionResult>('genes.export', path ? { path } : {}),
  genesImport: (path: string) => call<GeneActionResult>('genes.import', { path }),
  // ── откат, оценки и пометка «не ставить» (промт КАРМАНА #187) ──────────
  /** Откатить внедрённый ген: вернуть состояние «как было». */
  genesRollback: (gene: string) => call<GeneActionResult>('genes.rollback', { gene }),
  /** Оценка гену от 1 до 10 (звёздочки). */
  genesRate: (gene: string, score: number) =>
    call<GeneActionResult>('genes.rate', { gene, score }),
  /** Пометить ген «не ставить» (или снять пометку). */
  genesDismiss: (gene: string, on = true, reason?: string) =>
    call<GeneActionResult>('genes.dismiss', { gene, on, ...(reason ? { reason } : {}) }),
  copyFirstRun: () => call<CopyFirstRunSnapshot>('copy.first_run'),
  copyAnswer: (agree: boolean, mode?: CopyMode) =>
    call<GeneActionResult>('copy.answer', mode ? { agree, mode } : { agree }),
  copyMode: (mode: CopyMode) => call<GeneActionResult>('copy.mode', { mode }),
  // ── токен копии (25.11, #130) ────────────────────────────────────────────
  copyTokenStatus: () => call<CopyTokenStatus>('copy.token_status'),
  copyTokenRequest: (name?: string, section?: string) =>
    call<GeneActionResult & { id?: string; instance_id?: string }>(
      'copy.token_request',
      { name, section }
    ),
  copyTokenRequests: (section?: string) =>
    call<{ requests: CopyTokenRequest[] }>(
      'copy.token_requests',
      section ? { section } : {}
    ),
  copyTokenIssue: (args: { instance_id?: string; folder?: string; name?: string }) =>
    call<CopyTokenIssue>('copy.token_issue', args),
  copyTokenSet: (args: { token: string; instance_id?: string; folder?: string }) =>
    call<CopyTokenStatus & { bound?: boolean }>('copy.token_set', args),
  copyTokenCheck: (folder?: string) =>
    call<CopyTokenCheck>('copy.token_check', folder ? { folder } : {}),
  copyTokenTrust: (instance_id: string, key_id?: string) =>
    call<{ ok?: boolean; why?: string; error?: string }>('copy.token_trust', {
      instance_id,
      key_id
    }),
  // ── локальная база «МиниГена» (промт #92) ───────────────────────────────
  dbStatus: () => call<DbStatus>('db.status'),
  dbRecords: (kind?: string, limit?: number) =>
    call<{ ok: boolean; records: unknown[]; count: number }>('db.records', {
      kind,
      limit
    }),
  /** Выгрузка: путь выбирает оператор (диалог главного процесса). */
  dbExport: () => call<DbExportResult>('db.export'),
  /** Разбор файла выгрузки — ничего не меняет, только план и вопросы. */
  dbInspect: (path: string) => call<DbImportPlan>('db.inspect', { path }),
  /** Импорт: решения оператора по спорным записям («вид|ключ» → решение). */
  dbImport: (path: string, decisions?: Record<string, string>) =>
    call<DbImportReport>('db.import', { path, decisions }),
  /** Выбор файла выгрузки — диалог открывает главный процесс. */
  dbPickFile: () => call<{ ok: boolean; path?: string; canceled?: boolean }>('db.pick'),
  // ── «Черенки»: инструкция по установке копии другому (26.11) ───────────
  installGuide: () => call<InstallGuide>('install.guide')
}

/** Действия окна (не моста): перезапуск, метка сборки, состояние моста. */
export const desktop = {
  buildInfo: () => window.minigen.buildInfo(),
  relaunch: () => window.minigen.relaunch(),
  bridgeStatus: () => window.minigen.bridgeStatus()
}
