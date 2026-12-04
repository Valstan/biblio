import { useCallback, useEffect, useMemo, useState } from 'react'
import type { AgentChat, AgentDeletePlan, AgentDeleteResult, AgentsSnapshot, Area, KarmanChannel, Snapshot } from '@shared/types'
import { api } from '../api'
import { verdictClass } from '../format'
import {
  AREA_COLUMNS,
  DEFAULT_AREA_SORT,
  activityOf,
  nextSort,
  sortAreas,
  sortColumnsHint,
  type AreaSortKey
} from './areas-sort'
import { DRIVER_BUTTONS, driverHint, driverPosition, driverSwitchFailed, driverSwitchNote } from './driver-view'
import {
  LAUNCH_OPTIONS,
  launchConfirmText,
  launchHint,
  launchLabel,
  launchModeOfArea,
  launchSwitchFailed,
  launchSwitchNote,
  normalizeLaunchMode
} from './launch-view'
import ActionRow from './ActionRow'
import { areaActions, chatActions } from './agent-actions'
import {
  applyConfirmText,
  channelView,
  createConfirmText,
  mergedRows,
  registrySummary,
  registryWarning,
  validateDraft,
  type AgentDraft,
  type AgentRow,
  type MergedRow
} from './agents-view'
import { requestSections, sectionsInUse, sectionsOf } from './agents-requests'

interface Props {
  areas: Area[]
  snapshot: Snapshot | null
  run: (action: () => Promise<unknown>) => Promise<void>
  busy: boolean
  /** Агенты, запущенные **внутри** «МиниГена» (заказ владельца 28.11). */
  agentChats: AgentChat[]
  /** Открыть чат агента (переход в список ниток, диалог справа). */
  onOpenChat: (key: string) => void
  /** Обновить список чатов (после остановки сессии). */
  onRefreshChats?: () => void
}

/**
 * Вкладка «Агенты» — **области и агенты в одном списке**.
 *
 * ⚠️ **Заказ владельца 28.11: «Области» и «Агенты» — одно и то же.**
 * Раньше в окне было две вкладки, и они показывали разное: агент, созданный
 * в «Агентах», не появлялся в «Рабочих областях» (дефект записи конфига
 * областей), и владелец решал, что программа не работает. Теперь список
 * один: **строка — это область**, а агент (если он есть) — её содержание.
 *
 * Что показывает:
 * - **канал КАРМАНА**: жив или не настроен, откуда взят секрет и сколько
 *   разделов (заявки уходят в раздел своего проекта);
 * - **реестр агентов**: slug, название, роль, репозиторий, область и
 *   число заявок — и разделы, куда эти заявки ушли;
 * - **живое состояние области**: работает ли, вход, очки, водитель сессий
 *   и состояние сессий;
 * - действия: «Восстановить» агента (по реестру с GitHub), «Создать
 *   агента», «Создать область» и **«Починить список»** — пересобрать
 *   список областей по машине (после потери локального конфига).
 *
 * Окно **ничего не дублирует**: данные спрашиваются у моста командами
 * `agents.list`, `karman.status`, `areas.list` и `areas.rebuild`.
 */
export default function AgentsTab({
  areas,
  snapshot,
  run,
  busy,
  agentChats,
  onOpenChat,
  onRefreshChats
}: Props) {
  const [registry, setRegistry] = useState<AgentsSnapshot | null>(null)
  const [channel, setChannel] = useState<KarmanChannel | null>(null)
  const [note, setNote] = useState('')
  // Занятость наших действий (проводимых в этом окне): отдельна от занятости
  // моста, которая приходит props'ом.
  const [working, setWorking] = useState(false)
  const [creatingAgent, setCreatingAgent] = useState(false)
  const [creatingArea, setCreatingArea] = useState(false)
  const [draft, setDraft] = useState<AgentDraft>({ slug: '', title: '', role: '' })
  const [areaForm, setAreaForm] = useState({ slug: '', title: '', folder: '', karman: '' })
  // Удаление агента (промт КАРМАНА #208): сначала план, потом подтверждение.
  const [deleting, setDeleting] = useState<{ slug: string; plan: AgentDeletePlan } | null>(null)
  const [deleteResult, setDeleteResult] = useState<AgentDeleteResult | null>(null)
  // Сортировка по клику на шапку столбца (заказ владельца 24.11).
  // По умолчанию — по статусу «Работает», работающие сверху.
  const [sort, setSort] = useState(DEFAULT_AREA_SORT)
  /** Режим запуска агента **по умолчанию** (машинная настройка, #283). */
  const [defaultMode, setDefaultMode] = useState('')

  const load = useCallback(async () => {
    try {
      const [agents, karman, modes] = await Promise.all([
        api.agentsList(),
        api.karmanStatus().catch(() => null),
        api.agentsLaunchModes('').catch(() => null)
      ])
      setRegistry(agents)
      setChannel(karman)
      if (modes?.default) setDefaultMode(modes.default)
      setNote('')
    } catch (err) {
      setNote(`агентов не принесли: ${String((err as Error).message || err)}`)
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), 15000)
    return () => window.clearInterval(timer)
  }, [load])

  const runHere = async (action: () => Promise<unknown>, ok: string): Promise<boolean> => {
    try {
      await action()
      setNote(ok)
      await load()
      return true
    } catch (err) {
      setNote(String((err as Error).message || err))
      return false
    }
  }

  // Порядок строк: живые области (в порядке сортировки), потом агенты,
  // у которых область не заведена.
  const sorted = useMemo(() => sortAreas(areas, sort), [areas, sort])
  const rows = useMemo(() => mergedRows(sorted, registry), [sorted, registry])
  const channelInfo = channelView(channel)
  const warning = registryWarning(registry)
  // Куда уходят заявки: по каждому агенту и по всем вместе (для канала).
  const byAgent = requestSections(registry)
  const usedSections = sectionsInUse(byAgent)

  /**
   * Ячейка строки по колонке. Порядок ячеек задаётся `AREA_COLUMNS` — тем же
   * списком, что и шапки, — поэтому колонка водителя не может «уехать» в
   * конец: она в том же списке, что и остальные (промт #177, п. 2, 10).
   *
   * ⚠️ Промт КАРМАНА #182: колонки «Режим» больше нет — ручного режима в
   * «МиниГене» не осталось (автомат аккаунтов всегда включён, выключить его
   * нечем). «Водитель» на экране стал «Сессии», бывшие «Сессии» — «Состоянием».
   */
  const cell = (key: AreaSortKey, row: MergedRow) => {
    const area = row.live
    switch (key) {
      case 'area':
        return (
          <div className="cell-area">
            <div className="title ellipsis" title={area?.title || row.area}>
              {area?.title || row.area}
            </div>
            {/* ⚠️ Рабочая папка — в подсказку: в строке она занимала бы
                половину ширины и раздувала столбец (заказ владельца 29.11 —
                строка агента должна быть компактной). */}
            <div className="muted small ellipsis" title={area?.folder || row.area}>
              {row.area}
            </div>
            {area && <ActivityLine area={area} />}
            {row.areaMissing && <div className="small warn-line">область не заведена</div>}
          </div>
        )
      case 'account':
        if (!area) return <span className="muted">—</span>
        return (
          <>
            <div>{area.account?.state ?? '—'}</div>
            {area.account?.email && <div className="muted small">{area.account.email}</div>}
          </>
        )
      case 'points':
        return <>{area?.points?.points_today ?? '—'}</>
      case 'driver':
        // ⚠️ Промт КАРМАНА #182: на экране эта колонка называется «Сессии»
        // (словарь водителя прежний — поменялся только заголовок).
        return area ? (
          <DriverCell area={area} busy={busy} run={run} onNote={setNote} />
        ) : (
          <span className="muted">—</span>
        )
      case 'sessions':
        if (!area || area.sessions.length === 0) {
          return <span className="muted">—</span>
        }
        return (
          // ⚠️ Два чипа, а не три (заказ владельца 29.11 — строка агента
          // компактная): в столбце иначе они встают столбиком и строка
          // растёт вчетверо. Остальные — счётчиком «+N».
          <div className="chips">
            {area.sessions.slice(0, 2).map((session) => (
              <span
                key={session.session_id}
                className={`chip ${verdictClass(session.verdict)}`}
                title={session.reason}
              >
                {session.verdict}
                {session.fill ? ` ${session.fill}%` : ''}
              </span>
            ))}
            {area.sessions.length > 2 && (
              <span className="chip muted">+{area.sessions.length - 2}</span>
            )}
          </div>
        )
      default:
        return null
    }
  }

  /** Ячейка «Агент»: кто в этой области работает — **компактно** (заказ 29.11). */
  const agentCell = (row: MergedRow) => {
    const title = row.agent ? row.title : (row.live?.title || row.area)
    const details = [
      row.agent ? row.agent.slug : 'агента нет',
      row.agent?.role && row.agent.role !== '—' ? row.agent.role : '',
      row.agent?.repo && row.agent.repo !== '—' ? row.agent.repo : '',
      row.skills.length > 0 ? `скиллы: ${row.skills.join(', ')}` : ''
    ]
      .filter(Boolean)
      .join(' · ')
    return (
      <div className="cell-agent">
        <div className="title ellipsis" title={title}>
          {title}
        </div>
        {/* ⚠️ Подробности — одной строкой, а полный текст — в подсказке:
            строка агента должна быть компактной (заказ владельца 29.11). */}
        <div className="muted small ellipsis" title={details}>
          {details}
        </div>
        {/* ⚠️ Промт КАРМАНА #283: переключатель режима запуска агента —
            **свой десктоп / вкладка в «МиниГене» / вовсе без окна**. Он в
            ячейке агента, а не отдельной колонкой: строка и так узкая
            (заказ владельца 29.11). */}
        <label className="launch-cell" title={launchHint(launchModeOfArea(row.live, defaultMode))}>
          запуск:
          <select
            className="launch-select"
            value={String(row.live?.launch ?? '')}
            disabled={busy || working}
            onChange={(event) => void changeLaunch(row, event.target.value)}
          >
            <option value="">
              по умолчанию ({launchLabel(defaultMode)})
            </option>
            {LAUNCH_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        {row.missing.length > 0 && (
          <div className="small warn-line">в манифесте нет: {row.missing.join(', ')}</div>
        )}
      </div>
    )
  }

  /** Ячейка «Заявки»: сколько заявок и в какие разделы они ушли. */
  const requestCell = (row: MergedRow) => {
    const sections = row.agent ? sectionsOf(byAgent, row.agent.slug) : []
    return (
      <>
        {row.requests}
        {sections.length > 0 && (
          <div className="muted small">раздел: {sections.join(', ')}</div>
        )}
      </>
    )
  }

  const createAgent = async () => {
    const problems = validateDraft(draft)
    if (problems.length) {
      setNote(problems.join('; '))
      return
    }
    if (!window.confirm(createConfirmText(draft))) return
    const ok = await runHere(
      () => api.agentsCreate(draft),
      `агент «${draft.title}» заведён`
    )
    if (ok) {
      setCreatingAgent(false)
      setDraft({ slug: '', title: '', role: '' })
    }
  }

  const createArea = async () => {
    const res = await api.createArea(areaForm)
    if (res.error) {
      setNote(res.error)
      return
    }
    setNote(`область ${res.slug} создана`)
    setCreatingArea(false)
    setAreaForm({ slug: '', title: '', folder: '', karman: '' })
  }

  /**
   * Завести область агента, у которого её нет (или которая выпала из
   * списка). Рабочая папка — репозиторий агента.
   */
  const makeArea = async (row: MergedRow) => {
    const slug = row.agent?.slug ?? ''
    const repoName = (row.repo || '').split('/').pop() ?? ''
    const workspace = registry?.workspace ?? ''
    const res = await api.createArea({
      slug: row.area,
      title: row.title || row.area,
      folder: repoName && workspace ? `${workspace}/${repoName}` : '',
      karman: slug || row.area
    })
    if (res.error) {
      setNote(res.error)
      return
    }
    setNote(`область ${res.slug} создана`)
    await run(() => api.snapshot())
  }

  const restore = async (row: AgentRow) => {
    if (!window.confirm(applyConfirmText(row))) return
    await runHere(
      () => api.agentsApply(row.slug),
      `агент «${row.title}» восстановлен`
    )
  }

  /**
   * Запуск агента: **в том режиме, который выбран для области**
   * (промт КАРМАНА #283).
   *
   * ⚠️ Раньше здесь был вопрос «внутри «МиниГена» или в десктопе?». Теперь
   * вопрос снят: режим выбирается **переключателем** (на область и общий по
   * умолчанию), и агент стартует именно в нём — «видно без правки конфигов
   * руками».
   *
   * ⚠️ Один агент — одна сессия: повторный запуск открывает ту же переписку,
   * а не заводит вторую. Параллельная работа — **ещё один агент**.
   */
  const startAgent = async (row: MergedRow) => {
    const slug = row.agent?.slug ?? ''
    const mode = launchModeOfArea(row.live, defaultMode)
    if (!slug || mode === 'desktop') {
      await run(() => api.start(row.area))
      return
    }
    setWorking(true)
    try {
      const res = mode === 'tab'
        ? await api.agentsChatOpen(slug)
        : await api.agentsLaunchApply(slug, mode)
      if (res.error) {
        setNote(res.error)
        return
      }
      setNote(
        mode === 'tab'
          ? `агент «${res.title || slug}» запущен внутри «МиниГена» — чат с ним в своей вкладке`
          : `агент «${res.title || slug}» запущен без окна`
      )
      if (res.key) onOpenChat(res.key)
    } catch (err) {
      setNote(`запуск агента не вышел: ${String((err as Error).message || err)}`)
    } finally {
      setWorking(false)
    }
  }

  /**
   * Завершить сессию агента (заказ владельца 04.12: закрытие = остановка,
   * а не «прятать вкладку» — иначе агент продолжал жечь очки).
   *
   * ⚠️ Переписка остаётся на диске: её можно открыть снова.
   */
  const stopAgent = async (chat: AgentChat) => {
    if (!window.confirm(
      `Завершить сессию агента «${chat.title}»?\n\n` +
      'Агент остановится и перестанет жечь очки. Переписка останется на диске — ' +
      'открыть её можно снова.'
    )) return
    setWorking(true)
    try {
      const res = await api.agentsChatStop(chat.slug)
      if (res.error) {
        setNote(res.error)
        return
      }
      onRefreshChats?.()
      setNote(`сессия агента «${chat.title}» завершена, переписка осталась на диске`)
    } catch (err) {
      setNote(`не завершили: ${String((err as Error).message || err)}`)
    } finally {
      setWorking(false)
    }
  }

  /**
   * Перезапуск сессии агента (круговорот сессий, промт КАРМАНА #283).
   *
   * ⚠️ Агент, остановленный и открытый заново, **продолжает с того же
   * места**: переписка и ожидающее подтверждение остаются на диске.
   */
  const restartAgent = async (chat: AgentChat) => {
    setWorking(true)
    try {
      const res = await api.agentsChatRestart(chat.slug)
      if (res.error) {
        setNote(res.error)
        return
      }
      setNote(
        `агент «${chat.title}» перезапущен — переписка на месте (${res.messages ?? 0} реплик)`
      )
      if (res.key) onOpenChat(res.key)
      await run(() => api.snapshot())
    } catch (err) {
      setNote(`не перезапустили: ${String((err as Error).message || err)}`)
    } finally {
      setWorking(false)
    }
  }

  /**
   * Архивация сессии рантайма (круговорот сессий, промт КАРМАНА #283).
   *
   * ⚠️ Архивируется **сессия**, а не переписка: переписка и ожидающее
   * подтверждение остаются на диске.
   */
  const archiveAgent = async (chat: AgentChat) => {
    setWorking(true)
    try {
      const res = await api.agentsChatArchive(chat.slug, chat.session_id)
      if (res.error) {
        setNote(res.error)
        return
      }
      setNote(`сессия агента «${chat.title}» архивирована${res.why ? ` (${res.why})` : ''}`)
      await run(() => api.snapshot())
    } catch (err) {
      setNote(`не архивировали: ${String((err as Error).message || err)}`)
    } finally {
      setWorking(false)
    }
  }

  /**
   * Открыть **новую** сессию в окне (круговорот сессий, #283).
   *
   * ⚠️ «Один агент — одна сессия» (заказ владельца 28.11): новая сессия —
   * это **другой агент**, а не вторая сессия того же. Поэтому ищем агента,
   * у которого сессии ещё нет и чей режим — «вкладка в «МиниГене»».
   */
  const openNewSession = async () => {
    const busySlugs = new Set(agentChats.map((chat) => chat.slug))
    const areasBySlug = new Map(areas.map((area) => [area.slug, area]))
    const candidate = (registry?.agents ?? []).find((agent) => {
      const slug = (agent.slug || '').trim()
      if (!slug || busySlugs.has(slug)) return false
      const area = areasBySlug.get((agent.area || slug).replace(/^p-/, ''))
      const mode = launchModeOfArea(area, defaultMode)
      return mode === 'tab'
    })
    if (!candidate) {
      setNote(
        'новой сессии негде взять: у всех агентов либо уже есть сессия, либо режим «свой десктоп»/«без окна» (один агент — одна сессия)'
      )
      return
    }
    const slug = (candidate.slug || '').trim()
    setWorking(true)
    try {
      const res = await api.agentsChatOpen(slug)
      if (res.error) {
        setNote(res.error)
        return
      }
      setNote(`сессия агента «${res.title || slug}» открыта в окне`)
      if (res.key) onOpenChat(res.key)
      await run(() => api.snapshot())
    } catch (err) {
      setNote(`не открыли: ${String((err as Error).message || err)}`)
    } finally {
      setWorking(false)
    }
  }

  /**
   * Смена режима запуска агента (промт КАРМАНА #283).
   *
   * ⚠️ Порядок один и тот же: **записать выбор → остановить прежнее → поднять
   * новое**. Прежний десктоп останавливается (лишних процессов не остаётся),
   * а переписка и ожидающее подтверждение сохраняются — агент продолжит с
   * того же места.
   */
  const changeLaunch = async (row: MergedRow, mode: string) => {
    const current = launchModeOfArea(row.live, defaultMode)
    const want = normalizeLaunchMode(mode)
    if (!window.confirm(launchConfirmText(row.title, current, want))) return
    setWorking(true)
    try {
      const saved = await api.agentsLaunchSetMode(row.area, mode)
      if (launchSwitchFailed(saved)) {
        setNote(launchSwitchNote(saved))
        return
      }
      const res = await api.agentsLaunchApply(row.area, want)
      if (launchSwitchFailed(res)) {
        setNote(launchSwitchNote(res))
        return
      }
      setNote(launchSwitchNote(res))
      if (res.key) onOpenChat(res.key)
      await run(() => api.snapshot())
    } catch (err) {
      setNote(`режим не переключился: ${String((err as Error).message || err)}`)
    } finally {
      setWorking(false)
    }
  }

  /** Режим запуска по умолчанию (машинная настройка — не в репозитории). */
  const changeDefaultMode = async (mode: string) => {
    setWorking(true)
    try {
      const res = await api.agentsLaunchSetDefault(mode)
      if (launchSwitchFailed(res)) {
        setNote(launchSwitchNote(res))
        return
      }
      setDefaultMode(res.mode ?? mode)
      setNote(`режим запуска по умолчанию: ${res.title ?? launchLabel(mode)}`)
    } catch (err) {
      setNote(`режим по умолчанию не сохранён: ${String((err as Error).message || err)}`)
    } finally {
      setWorking(false)
    }
  }

  /**
   * Удаление агента целиком (промт КАРМАНА #208): сначала **план** (что
   * именно исчезнет), потом подтверждение. Необратимо — поэтому двумя
   * шагами.
   */
  const askDelete = async (area: Area) => {
    setDeleteResult(null)
    await runHere(
      async () => {
        const plan = await api.deleteAgentPlan(area.slug)
        setDeleting({ slug: area.slug, plan })
      },
      ''
    )
  }

  /** Подтверждение: удалить. */
  const confirmDelete = async () => {
    if (!deleting) return
    const slug = deleting.slug
    await runHere(
      async () => {
        const res = await api.deleteAgent(slug)
        setDeleteResult(res)
        if (res.ok) {
          setDeleting(null)
        }
      },
      ''
    )
  }

  const restoreRegistry = async () => {
    if (!window.confirm(
      'Вернуть локальную копию реестра к состоянию GitHub?\n\n' +
      'Правки локальной копии будут потеряны — источник правды это GitHub.\n\n' +
      'Продолжить?'
    )) return
    await runHere(
      () => api.agentsRegistryRestore(),
      'локальная копия реестра приведена к GitHub'
    )
  }

  /** Пересобрать список областей по машине (после потери локального конфига). */
  const rebuildAreas = async () => {
    const res = await api.areasRebuild()
    if (res.error) {
      setNote(res.error)
      return
    }
    const added = res.added ?? []
    setNote(
      `список областей пересобран: всего ${res.areas ?? 0}` +
      (added.length ? `, добавлено: ${added.join(', ')}` : '')
    )
    await run(() => api.snapshot())
  }

  /**
   * Действие строки агента — по ключу кнопки.
   *
   * ⚠️ Кнопок много, а строка узкая (заказ владельца 29.11), поэтому в узком
   * виде кнопки — **значки**, а подпись приходит по наведению. Значит, смысл
   * кнопки должен быть виден и без наведения: он есть в подсказке, которая
   * появляется **над** кнопкой.
   */
  const runAreaAction = async (row: MergedRow, key: string) => {
    switch (key) {
      case 'start':
        await (row.agent ? startAgent(row) : run(() => api.start(row.area)))
        return
      case 'stop':
        await run(() => api.stop(row.area))
        return
      case 'restart':
        await run(() => api.restart(row.area))
        return
      case 'relogin':
        await run(() => api.relogin(row.area))
        return
      case 'folder':
        if (row.live?.folder) await api.openFolder(row.live.folder)
        return
      case 'delete':
        if (row.live) await askDelete(row.live)
        return
      case 'make-area':
        await makeArea(row)
        return
      case 'restore':
        if (row.agent) await restore(row.agent)
        return
      default:
        return
    }
  }

  return (
    <section>
      <div className="row head">
        <h2>Агенты</h2>
        <div className="row">
          {/* ⚠️ Промт КАРМАНА #283: общий режим запуска — **настройка
              машины** (не в репозитории): область без своего режима берёт его. */}
          <label
            className="launch-cell"
            title="Режим запуска по умолчанию: как запускать агента, у которого область своего режима не объявила. Это настройка этой машины — в публичный репозиторий она не едет."
          >
            запуск по умолчанию:
            <select
              className="launch-select"
              value={defaultMode}
              disabled={busy || working}
              onChange={(event) => void changeDefaultMode(event.target.value)}
            >
              {LAUNCH_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <button className="ghost" onClick={() => void load()} disabled={busy}>
            Обновить
          </button>
          <button
            className="ghost"
            onClick={() => void rebuildAreas()}
            disabled={busy}
            title="Пересобрать список областей по машине: конфиг, его копия, каталоги данных и реестр агентов"
          >
            Починить список
          </button>
          <button
            className="ghost"
            onClick={() => setCreatingArea((value) => !value)}
            disabled={busy}
          >
            Создать область
          </button>
          <button
            onClick={() => setCreatingAgent((value) => !value)}
            disabled={busy}
          >
            Создать агента
          </button>
        </div>
      </div>

      {note && <div className="banner">{note}</div>}
      {warning && (
        <div className="banner warn">
          {warning}.{' '}
          <button className="ghost" onClick={() => void restoreRegistry()} disabled={busy}>
            Вернуть как на GitHub
          </button>
        </div>
      )}

      {creatingAgent && (
        <div className="card create">
          <h3>Новый агент</h3>
          <p className="muted small">
            Создание заведёт репозиторий на GitHub, область, конституцию и
            скиллы и запишет агента в реестр — поэтому спрашиваем подтверждение.
          </p>
          <div className="grid4">
            <label>
              slug (латиницей)
              <input
                value={draft.slug}
                onChange={(event) =>
                  setDraft({ ...draft, slug: event.target.value.toLowerCase() })
                }
                placeholder="например: ideas"
              />
            </label>
            <label>
              название
              <input
                value={draft.title}
                onChange={(event) => setDraft({ ...draft, title: event.target.value })}
                placeholder="например: Идеи"
              />
            </label>
            <label>
              роль
              <input
                value={draft.role}
                onChange={(event) => setDraft({ ...draft, role: event.target.value })}
                placeholder="чем он занимается"
              />
            </label>
          </div>
          <div className="row" style={{ marginTop: 10 }}>
            <button className="primary" onClick={() => void createAgent()} disabled={busy}>
              Создать
            </button>
            <button className="ghost" onClick={() => setCreatingAgent(false)} disabled={busy}>
              Отмена
            </button>
          </div>
        </div>
      )}

      {creatingArea && (
        <div className="card create">
          <h3>Новая область</h3>
          <div className="grid4">
            <label>
              slug (латиницей)
              <input
                value={areaForm.slug}
                onChange={(event) => setAreaForm({ ...areaForm, slug: event.target.value })}
                placeholder="например sarafan2"
              />
            </label>
            <label>
              Название
              <input
                value={areaForm.title}
                onChange={(event) => setAreaForm({ ...areaForm, title: event.target.value })}
                placeholder="Сарафан 2"
              />
            </label>
            <label>
              Рабочая папка
              <input
                value={areaForm.folder}
                onChange={(event) => setAreaForm({ ...areaForm, folder: event.target.value })}
                placeholder="D:\valstan\REPO\sarafan"
              />
            </label>
            <label>
              Раздел КАРМАНА
              <input
                value={areaForm.karman}
                onChange={(event) => setAreaForm({ ...areaForm, karman: event.target.value })}
                placeholder="SARAFAN"
              />
            </label>
          </div>
          <p className="muted small">
            Раздел КАРМАНА — имя проекта области в библиотеке промтов (например
            <code> SARAFAN</code>). По нему промт из «Хранилища промтов» уходит в
            эту область; если раздел не совпадает, задание не отправляется — оно
            ушло бы не туда.
          </p>
          <div className="row">
            <button className="primary" onClick={() => void createArea()} disabled={busy}>
              Создать
            </button>
            <button className="ghost" onClick={() => setCreatingArea(false)}>
              Отмена
            </button>
          </div>
        </div>
      )}

      <div className="card">
        <h3>Канал КАРМАНА</h3>
        <p className="muted small">
          Заявки уходят в раздел своего проекта; если раздела нет — он
          заводится сам.
        </p>
        <p className="muted small">
          Заявки агентов ушли в разделы:{' '}
          <span className="title">{usedSections.length ? usedSections.join(', ') : 'пока никуда'}</span>
        </p>
        <p>
          <span className={`chip ${channelInfo.tone === 'ok' ? 'ok' : channelInfo.tone === 'warn' ? 'warn' : 'bad'}`}>
            {channelInfo.label}
          </span>{' '}
          <span className="muted small">{channelInfo.detail}</span>
        </p>
        {channelInfo.sections.length > 0 && (
          <div>
            <p className="muted small">Разделы канала:</p>
            <div className="chips">
              {channelInfo.sections.map((name) => (
                <span key={name} className="chip muted">
                  {name}
                </span>
              ))}
            </div>
          </div>
        )}
      </div>

      <div className="card">
        <h3>Реестр агентов</h3>
        <p className="muted small">{registrySummary(registry)}</p>
      </div>

      {/* ⚠️ Агенты, запущенные **внутри** «МиниГена» (заказ владельца 28.11).
          Закрытый чат не останавливает агента: работа идёт, переписка
          сохраняется — и вопрос агента («подтвердите действие») виден здесь.
          ⚠️ Промт КАРМАНА #283: это **круговорот сессий в одном окне** —
          переключение, перезапуск, остановка, архивация и открытие новой. */}
      <div className="card">
        <div className="row head">
          <h3>Агенты внутри «МиниГена»</h3>
          <button className="ghost" onClick={() => void openNewSession()} disabled={working}>
            Открыть новую
          </button>
        </div>
        {agentChats.length === 0 ? (
          <p className="muted small">
            Ни один агент не запущен внутри «МиниГена». Кнопка «Старт» у
            агента спросит, где его запустить: внутри «МиниГена» (своя
            вкладка с чатом) или в десктопе Минимакса.
          </p>
        ) : (
          <table className="grid compact agents">
            <thead>
              <tr>
                <th>Агент</th>
                <th>Режим</th>
                <th>Область (вход)</th>
                <th>Рабочее место</th>
                <th>Переписка</th>
                <th>Действия</th>
              </tr>
            </thead>
            <tbody>
              {agentChats.map((chat) => (
                <tr key={chat.key}>
                  <td>
                    <div className="title ellipsis">{chat.title}</div>
                    <div className="muted small ellipsis">{chat.slug}</div>
                    {/* ⚠️ Промт КАРМАНА #472: чужой агент (круг флота) — не наш:
                        программа им не управляет, и окно говорит об этом прямо. */}
                    {chat.foreign && (
                      <div className="small warn-line">агент круга флота — им управляет круг</div>
                    )}
                    {chat.pending && (
                      <div className="small warn-line">ждёт вашего ответа</div>
                    )}
                  </td>
                  <td className="muted small ellipsis" title={launchHint(chat.mode)}>
                    {chat.mode_title || launchLabel(chat.mode)}
                  </td>
                  <td className="muted small ellipsis">{chat.area || '—'}</td>
                  <td className="muted small ellipsis">{chat.repo || '—'}</td>
                  <td className="muted small">{chat.messages} реплик</td>
                  <td className="act-cell">
                    {/* Ряд кнопок — в одну строку (заказ владельца 29.11). */}
                    <ActionRow
                      actions={chatActions(chat.foreign)}
                      disabled={working}
                      onAction={(key) => {
                        if (key === 'open-chat') onOpenChat(chat.key)
                        else if (key === 'stop-agent') void stopAgent(chat)
                        else if (key === 'restart-agent') void restartAgent(chat)
                        else if (key === 'archive-agent') void archiveAgent(chat)
                      }}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {deleting && (
        <div className="card delete-card">
          <h3>Удаление агента: {deleting.plan.title || deleting.slug}</h3>
          <p className="muted small">
            Удаление <strong>необратимо</strong>: агента не будет ни в списке
            областей, ни среди запущенных, ни в разборе сессий. Ниже — что
            именно исчезнет.
          </p>
          <div className="delete-list">
            {deleting.plan.targets.map((target) => (
              <div className="delete-target" key={`${target.what}:${target.path}`}>
                <span className="delete-what">{target.what}</span>
                <span className="muted small">{target.path}</span>
                {!target.exists && <span className="muted small"> — на диске нет</span>}
              </div>
            ))}
            <div className="delete-target">
              <span className="delete-what">запись в настройке областей</span>
              <span className="muted small">{deleting.plan.slug}</span>
            </div>
          </div>
          {deleting.plan.note && (
            <p className="muted small">{deleting.plan.note}</p>
          )}
          {!deleting.plan.can_delete && (
            <div className="banner bad">
              <div>Удаление не проходит: {deleting.plan.why}</div>
              {deleting.plan.git.unpushed.length > 0 && (
                <>
                  <div>Не отправлено на GitHub (коммиты):</div>
                  <ul>
                    {deleting.plan.git.unpushed.map((line) => (
                      <li key={line}>{line}</li>
                    ))}
                  </ul>
                </>
              )}
              {deleting.plan.git.dirty.length > 0 && (
                <>
                  <div>Не закоммичено (файлы):</div>
                  <ul>
                    {deleting.plan.git.dirty.map((file) => (
                      <li key={file}>{file}</li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}
          <div className="row">
            <button
              className="danger"
              disabled={busy || !deleting.plan.can_delete}
              onClick={() => void confirmDelete()}
            >
              Удалить
            </button>
            <button className="ghost" onClick={() => setDeleting(null)} disabled={busy}>
              Отмена
            </button>
          </div>
        </div>
      )}

      {deleteResult && !deleteResult.ok && (
        <div className="banner bad">
          Удаление не прошло: {deleteResult.error ?? 'причина неизвестна'}
          {deleteResult.failed && deleteResult.failed.length > 0 && (
            <ul>
              {deleteResult.failed.map((item) => (
                <li key={item.what}>
                  {item.what}
                  {item.why ? ` — ${item.why}` : ''}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <table className="grid agents agents-list">
        <thead>
          <tr>
            <th className="col-agent">Агент</th>
            {AREA_COLUMNS.map((column) => (
              <th key={column.key} className={`col-${column.key}`}>
                <button
                  className={`sort${sort.key === column.key ? ' active' : ''}`}
                  onClick={() => setSort((current) => nextSort(current, column.key))}
                  // Список столбцов в подсказке — из того же `AREA_COLUMNS`,
                  // что и шапки ⇒ подсказка всегда совпадает с экраном
                  // (промт КАРМАНА #182, п. 6).
                  title={`Сортировать по этому столбцу. Столбцы: ${sortColumnsHint()}`}
                >
                  {column.label}
                  {sort.key === column.key ? (sort.dir === 'asc' ? ' ▲' : ' ▼') : ''}
                </button>
              </th>
            ))}
            <th className="col-requests">Заявки</th>
            <th className="col-actions">Действия</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={AREA_COLUMNS.length + 3} className="muted">
                Ни агентов, ни областей. Нажмите «Создать агента» или
                «Починить список» — список соберётся по машине.
              </td>
            </tr>
          ) : (
            rows.map((row) => (
              <tr
                key={row.area}
                // ⚠️ Промт КАРМАНА #208: работающий агент помечен **цветом
                // всей строки** (колонки «Работает» больше нет).
                className={row.live?.running ? 'row-running' : undefined}
              >
                <td className="col-agent">{agentCell(row)}</td>
                {AREA_COLUMNS.map((column) => (
                  <td key={column.key} className={`col-${column.key}`}>
                    {cell(column.key, row)}
                  </td>
                ))}
                <td className="muted">{requestCell(row)}</td>
                <td className="act-cell">
                  {/* ⚠️ Ряд кнопок — **в одну строку** (заказ владельца 29.11):
                      надписи, если помещаются, иначе значки с подсказкой над
                      кнопкой. */}
                  <ActionRow
                    actions={areaActions(row)}
                    disabled={busy}
                    onAction={(key) => void runAreaAction(row, key)}
                  />
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>

      {snapshot && (
        <p className="muted small">
          Каталоги областей: {snapshot.areas_root} · боевые демоны: {snapshot.daemon_dir} · журнал:{' '}
          {snapshot.journal_path}
        </p>
      )}
    </section>
  )
}

/**
 * Счётчик активности области (промт КАРМАНА #208): сколько раз агент получал
 * аккаунты и обновления аккаунтов MiniMax из Кармана. Значение приходит из
 * моста — его считает автомат аккаунтов по журналу, а не человек на глаз.
 *
 * ⚠️ Порядок списка внутри блока строится по этому же счётчику (см.
 * `areas-sort.ts`), поэтому он виден не только в отчёте, но и в проверке.
 */
function ActivityLine({ area }: { area: Area }) {
  const activity = area.activity
  const total = activityOf(area)
  const granted = activity?.granted ?? 0
  const updated = activity?.updated ?? 0
  const title = activity?.last
    ? `Активность: ${total} (выдач: ${granted}, обновлений: ${updated}); последнее событие ${activity.last}`
    : `Активность: ${total} (выдач: ${granted}, обновлений: ${updated})`
  return (
    // ⚠️ В строке — только счётчик (заказ владельца 29.11: строка компактная),
    // разбивка (выдачи и обновления) — в подсказке.
    <div className="muted small activity ellipsis" title={title}>
      активность: {total}
    </div>
  )
}

/**
 * Ячейка «Сессии» (на экране так с 27.11, промт КАРМАНА #182; раньше колонка
 * называлась «Водитель»): **две небольшие кнопки** — «Миниген» и «Оператор»,
 * и короткая строка «сейчас: …», которая колонку не раздувает (полный текст —
 * во всплывающей подсказке).
 *
 * ⚠️ Положений **два**: «Миниген» и «Оператор» (в этом порядке). «Внешнее
 * управление» и «Оператор» — одно и то же положение: управление внешнее, а
 * оператор или другой агент — без разницы.
 */
function DriverCell({
  area,
  busy,
  run,
  onNote
}: {
  area: Area
  busy: boolean
  run: (action: () => Promise<unknown>) => Promise<void>
  /** Сказать в окне, чем кончилась смена водителя (успех или отказ). */
  onNote?: (text: string) => void
}) {
  const position = driverPosition(area)
  const now = area.driverNow
  const byRule = now?.source === 'правило'
  const nowText = now?.title
    ? `сейчас: ${now.title}${byRule ? ' (по правилу)' : ''}`
    : 'сейчас: —'
  const nowTitle = now?.why ? `${nowText} — ${now.why}` : nowText
  return (
    <>
      <div className="driver-switch">
        {DRIVER_BUTTONS.map((button) => (
          <button
            key={button.value}
            className={`driver-btn ${position === button.value ? 'on' : 'off'}`}
            disabled={busy}
            // У включённой кнопки — полная подсказка: что значит положение и
            // кто водит на самом деле (и почему).
            title={position === button.value ? driverHint(area) : button.hint}
            aria-pressed={position === button.value}
            onClick={() =>
              void run(async () => {
                const res = await api.setDriver(area.slug, button.value)
                const note = driverSwitchNote(res)
                // ⚠️ Отказ моста — **видимая ошибка**, а не «ничего не
                // произошло»: иначе владелец ищет поломку в кнопке (живой
                // случай 29.11 — запись конфига была заперта стражем, и окно
                // молчало об отказе).
                if (driverSwitchFailed(res)) throw new Error(note)
                onNote?.(note)
              })
            }
          >
            {button.label}
          </button>
        ))}
      </div>
      <div className="muted small driver-now" title={nowTitle}>
        {nowText}
      </div>
    </>
  )
}
