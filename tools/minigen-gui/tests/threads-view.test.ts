import { describe, expect, it } from 'vitest'
import type { AgentChat, FleetSnapshot } from '../src/shared/types'
import {
  closeConfirmText,
  closeDecision,
  closePlan,
  emptyHistoryNote,
  fleetKey,
  historyTarget,
  modeTitleOf,
  STATE_QUESTION,
  STATE_UNFINISHED,
  STATE_WORKING,
  threadRows,
  type ThreadRow
} from '../src/renderer/src/tabs/threads-view'
import {
  forgetThreadHistory,
  historyCacheKey,
  loadThreadHistory,
  threadMessages
} from '../src/renderer/src/tabs/thread-history'
import { shouldSendOnKey } from '../src/renderer/src/tabs/chat-view'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Приёмка объединённого экрана ниток (промт КАРМАНА #477).
 *
 * Заказ владельца (01.12.2026, голосом): вкладки «Агенты» и «Флот» — **одна**;
 * нитки не делятся на «таких и не таких»; открытие нитки показывает
 * **историю**; закрытие — вместе с сессией и без потери вопроса; поле ввода
 * многострочное; две нитки одного репозитория в разных деревьях видны
 * раздельно.
 *
 * Здесь проверяется **правило**, а не «на глаз»: список, закрытие, ввод и
 * история — чистая логика, которую можно прогнать без окна и без машины.
 */

/** Чат агента программы (своя нитка). */
function chat(over: Partial<AgentChat> = {}): AgentChat {
  return {
    key: 'agent:ideas',
    slug: 'ideas',
    title: 'Идеи',
    area: 'ideas',
    repo: 'D:\\valstan\\REPO\\ideas',
    started_at: 0,
    mode: 'tab',
    mode_title: 'вкладка в «МиниГене»',
    session_id: 'sess-1',
    pid: 4242,
    pending: null,
    messages: 3,
    open: true,
    ...over
  }
}

/** Чат круга флота (чужая нитка). */
function fleetChat(over: Partial<AgentChat> = {}): AgentChat {
  return {
    key: 'agent:fleet-trener',
    slug: 'fleet-trener',
    title: 'тренер',
    area: 'trener',
    repo: 'D:\\valstan\\REPO\\trener',
    started_at: 0,
    mode: 'headless',
    mode_title: 'без окна',
    session_id: 'sess-9',
    pid: 777,
    pending: null,
    messages: 0,
    open: false,
    foreign: true,
    ...over
  }
}

/** Снимок флота. */
function fleet(over: Partial<FleetSnapshot> = {}): FleetSnapshot {
  return {
    cap: 10,
    live: 2,
    free: 8,
    sessions: [],
    circle: [],
    workers: [],
    manager: { pid: 1, alive: true },
    watcher: { pid: 2, alive: true },
    notes: [],
    turn: 'trener',
    ...over
  }
}

describe('(а) один список: и агенты программы, и нитки круга', () => {
  it('в списке видны обе нитки — без деления на группы', () => {
    const rows = threadRows({
      chats: [chat(), fleetChat()],
      fleet: fleet()
    })
    const titles = rows.map((row) => row.title)
    expect(titles).toContain('Идеи')
    expect(titles).toContain('тренер')
    // ⚠️ Одна таблица, а не две: порядок — по названию, а не «сначала
    // программа, потом круг».
    expect(rows.length).toBe(2)
  })

  it('режим запуска — столбец, а не отдельный список', () => {
    const rows = threadRows({
      chats: [chat({ mode: 'tab', mode_title: 'вкладка в «МиниГене»' })],
      fleet: fleet()
    })
    const row = rows.find((item) => item.title === 'Идеи')
    expect(row?.mode).toBe('tab')
    expect(row?.modeTitle).toBe('вкладка в «МиниГене»')
    // У нитки вне программы режим свой — и он тоже столбец.
    expect(modeTitleOf('', true)).toBe('вне программы')
  })

  it('в строке видны: название, область, что делает, режим, состояние, pid и ветка', () => {
    const rows = threadRows({
      chats: [chat()],
      fleet: fleet({
        sessions: [
          {
            area: 'ideas',
            title: 'ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт #477',
            session_id: 'sess-1',
            status: 'started',
            since: 0,
            kind: 'conversation',
            worktree: 'D:\\valstan\\REPO\\biblio-mg2',
            branch: 'feat/unified-threads'
          }
        ]
      })
    })
    const row = rows[0]
    expect(row.title).toBe('Идеи')
    expect(row.area).toBe('ideas')
    expect(row.task).toContain('#477')
    expect(row.modeTitle).toBe('вкладка в «МиниГене»')
    expect(row.state).toBe(STATE_WORKING)
    expect(row.pid).toBe(4242)
    expect(row.branch).toBe('feat/unified-threads')
  })

  it('состояние нитки — словами, как в таблице флота', () => {
    const rows = threadRows({
      chats: [],
      fleet: fleet({
        circle: [
          {
            section: 'trener',
            area: 'trener',
            priority: 1,
            repo: 'Valstan/trener',
            base_branch: 'origin/main',
            auto_merge: false,
            state: 'воркер жив, сессия закрыта',
            worker_pid: 909
          }
        ]
      })
    })
    expect(rows[0].state).toBe('воркер жив, сессия закрыта')
    expect(rows[0].pid).toBe(909)
    expect(rows[0].repo).toBe('Valstan/trener')
  })
})

describe('(б) открытие нитки показывает историю, переоткрытие — ту же', () => {
  it('у нитки внутри программы история — из хранилища чатов', () => {
    const rows = threadRows({ chats: [chat()], fleet: fleet() })
    const target = historyTarget(rows[0])
    expect(target.kind).toBe('chat')
    expect(target.chatKey).toBe('agent:ideas')
  })

  it('у нитки вне программы история — из сессии области', () => {
    const rows = threadRows({
      chats: [],
      fleet: fleet({
        sessions: [
          {
            area: 'trener',
            title: 'задание круга',
            session_id: 'sess-9',
            status: 'started',
            since: 0,
            kind: 'conversation'
          }
        ]
      })
    })
    const target = historyTarget(rows[0])
    expect(target.kind).toBe('session')
    expect(target.slug).toBe('trener')
    expect(target.sessionId).toBe('sess-9')
  })

  it('переоткрытие нитки показывает ту же историю, а не пустой чат', async () => {
    let calls = 0
    const loader = async () => {
      calls += 1
      return threadMessages([
        { role: 'user', text: 'сделай' },
        { role: 'assistant', text: 'сделано' }
      ])
    }
    const target = { kind: 'session' as const, chatKey: '', slug: 'trener', sessionId: 'sess-9' }
    const first = await loadThreadHistory(target, loader)
    const second = await loadThreadHistory(target, loader)
    expect(first).toHaveLength(2)
    expect(second).toEqual(first)
    // ⚠️ Повторное открытие не должно заново дёргать мост.
    expect(calls).toBe(1)
    expect(historyCacheKey(target)).toBe('session:sess-9')
    forgetThreadHistory(target)
    const third = await loadThreadHistory(target, loader)
    expect(calls).toBe(2)
    expect(third).toEqual(first)
  })

  it('если истории нет — честная пустая лента с пояснением', () => {
    const rows = threadRows({ chats: [], fleet: fleet() })
    expect(emptyHistoryNote(null)).toContain('Выберите нитку')
    const note = emptyHistoryNote(rows[0])
    expect(note.length).toBeGreaterThan(10)
  })

  it('нитка без переписки и без сессии — история «нет», а не чужой чат', () => {
    // ⚠️ Такая нитка (проект круга, который не пошёл) не должна открывать
    // чат «Управляющего»: оттуда можно отправить не туда.
    const rows = threadRows({
      chats: [],
      fleet: fleet({
        circle: [
          {
            section: 'trener',
            area: 'trener',
            priority: 1,
            repo: 'Valstan/trener',
            base_branch: 'origin/main',
            auto_merge: false,
            state: 'готов',
            worker_pid: 0
          }
        ]
      })
    })
    const target = historyTarget(rows[0])
    expect(target.kind).toBe('none')
    expect(target.chatKey).toBe('')
    expect(emptyHistoryNote(rows[0])).toContain('нет ни переписки')
  })

  it('нитка круга с репликами в окне — история из хранилища чатов', () => {
    const rows = threadRows({
      chats: [fleetChat({ messages: 4, open: true })],
      fleet: fleet()
    })
    expect(historyTarget(rows[0]).kind).toBe('chat')
  })

  it('нитка круга без реплик, но с живой сессией — история из сессии области', () => {
    const rows = threadRows({
      chats: [fleetChat({ messages: 0, open: false })],
      fleet: fleet()
    })
    expect(historyTarget(rows[0]).kind).toBe('session')
  })
})

describe('(в) закрытие с ожидающим вопросом не теряет вопрос', () => {
  it('закрытие отказывается с причиной, пока агент ждёт ответа', () => {
    const rows = threadRows({
      chats: [
        chat({
          pending: {
            tool: 'write_file',
            reason: 'подтвердите действие',
            args: {},
            call_id: 'call-1'
          }
        })
      ],
      fleet: fleet()
    })
    const row = rows[0]
    expect(row.state).toBe(STATE_QUESTION)
    const decision = closeDecision(row)
    expect(decision.ok).toBe(false)
    expect(decision.reason).toContain('ждёт вашего ответа')
    // ⚠️ Строка остаётся в списке с пометкой «есть вопрос».
    expect(row.pending).toBe(true)
    expect(row.state).toBe(STATE_QUESTION)
  })

  it('без ожидающего вопроса закрыть можно', () => {
    const rows = threadRows({ chats: [chat()], fleet: fleet() })
    const decision = closeDecision(rows[0])
    expect(decision.ok).toBe(true)
    expect(decision.reason).toBe('')
  })

  it('в подтверждении сказано, что сессия завершается, а переписка остаётся', () => {
    const rows = threadRows({
      chats: [chat()],
      fleet: fleet({
        sessions: [
          {
            area: 'ideas',
            title: 'задание',
            session_id: 'sess-1',
            status: 'started',
            since: 0,
            kind: 'conversation'
          }
        ]
      })
    })
    const text = closeConfirmText(rows[0])
    // ⚠️ Заказ владельца 04.12: закрытие = **завершение сессии** (агент
    // останавливается и перестаёт жечь очки), а не «прятать вкладку».
    expect(text).toContain('Завершить сессию')
    expect(text).toContain('перестанет жечь очки')
    expect(text).toContain('Переписка останется на диске')
  })

  it('своя нитка закрывается остановкой агента, и её чат уходит из списка', () => {
    const rows = threadRows({ chats: [chat()], fleet: fleet() })
    const plan = closePlan(rows[0])
    expect(plan.action).toBe('stop-agent')
    expect(plan.slug).toBe('ideas')
    // ⚠️ Чат уходит из списка чатов окна — иначе «закрытие» ничего бы не
    // убрало из списка.
    expect(plan.chatKey).toBe('agent:ideas')
  })

  it('нитка круга закрывается вместе с сессией, а не остановкой агента', () => {
    const rows = threadRows({ chats: [fleetChat()], fleet: fleet() })
    const plan = closePlan(rows[0])
    // ⚠️ Ниткой круга управляет круг: программа закрывает **сессию**.
    expect(plan.action).toBe('close-session')
    expect(plan.area).toBe('trener')
    expect(plan.sessionId).toBe('sess-9')
    expect(plan.chatKey).toBe('agent:fleet-trener')
  })

  it('нитка круга без живой сессии — честный отказ', () => {
    const rows = threadRows({
      chats: [fleetChat({ session_id: '' })],
      fleet: fleet()
    })
    const plan = closePlan(rows[0])
    expect(plan.action).toBe('refuse')
    expect(plan.reason).toContain('круг')
  })

  it('с ожидающим вопросом закрытие отказывается — вопрос не теряется', () => {
    const rows = threadRows({
      chats: [
        chat({
          pending: {
            tool: 'write_file',
            reason: 'подтвердите действие',
            args: {},
            call_id: 'call-1'
          }
        })
      ],
      fleet: fleet()
    })
    const plan = closePlan(rows[0])
    expect(plan.action).toBe('refuse')
    expect(plan.reason).toContain('ждёт вашего ответа')
  })
})

describe('(г) поле ввода многострочное', () => {
  it('Enter не отправляет — только переносит строку', () => {
    expect(shouldSendOnKey('Enter')).toBe(false)
    expect(shouldSendOnKey('Enter', false, false)).toBe(false)
  })

  it('Ctrl+Enter и Cmd+Enter отправляют', () => {
    expect(shouldSendOnKey('Enter', true, false)).toBe(true)
    expect(shouldSendOnKey('Enter', false, true)).toBe(true)
  })

  it('прочие клавиши не отправляют', () => {
    expect(shouldSendOnKey('a', true, true)).toBe(false)
    expect(shouldSendOnKey('Escape', true, true)).toBe(false)
  })
})

describe('(д) две нитки одного репозитория в разных деревьях', () => {
  it('видны раздельно: своё дерево и своя ветка', () => {
    const rows = threadRows({
      chats: [],
      fleet: fleet({
        sessions: [
          {
            area: 'rmz',
            title: 'полоса 1',
            session_id: 'sess-band1',
            status: 'started',
            since: 0,
            kind: 'conversation',
            worktree: 'D:\\valstan\\REPO\\biblio',
            branch: 'feat/band-1'
          },
          {
            area: 'rmz',
            title: 'полоса 2',
            session_id: 'sess-band2',
            status: 'started',
            since: 0,
            kind: 'conversation',
            worktree: 'D:\\valstan\\REPO\\biblio\\.claude\\worktrees\\m2',
            branch: 'feat/band-2'
          }
        ]
      })
    })
    expect(rows.length).toBe(2)
    const bands = rows.map((row) => row.branch).sort()
    expect(bands).toEqual(['feat/band-1', 'feat/band-2'])
    const trees = rows.map((row) => row.worktree)
    expect(new Set(trees).size).toBe(2)
    // ⚠️ Одна область — одна сессия относится к **одному дереву**: две нитки
    // в разных деревьях — разные строки, а не конфликт.
    expect(rows[0].key).not.toBe(rows[1].key)
  })

  it('нитка круга и своя нитка программы в одной области — разные строки', () => {
    const rows = threadRows({
      chats: [chat(), fleetChat({ area: 'ideas', slug: 'fleet-ideas' })],
      fleet: fleet()
    })
    expect(rows.length).toBe(2)
    expect(rows.map((row) => row.key).sort()).toEqual(
      ['agent:ideas', fleetKey('ideas')].sort()
    )
  })
})

describe('экран один: вкладок «Агенты» и «Флот» отдельно больше нет', () => {
  it('в списке вкладок нет «Флота», «Агенты» — на месте', () => {
    const ids = TABS.map((item) => item.id)
    const labels = TABS.map((item) => item.label)
    expect(ids).toContain('agents')
    expect(labels).toContain('Агенты')
    expect(ids).not.toContain('fleet')
    expect(labels).not.toContain('Флот')
  })
})

describe('заказ владельца 04.12: нитка видна честно — «работает» и «не закончено»', () => {
  it('идущий ход — состояние «работает», а не «молчит»', () => {
    const rows = threadRows({ chats: [chat({ busy: true })], fleet: null })
    expect(rows[0].state).toBe(STATE_WORKING)
  })

  it('ход, упершийся в лимит шагов, — «не закончено», а не «сделано»', () => {
    const rows = threadRows({
      chats: [chat({ busy: false, last_status: 'limit' })],
      fleet: null
    })
    expect(rows[0].state).toBe(STATE_UNFINISHED)
    expect(rows[0].tone).toBe('warn')
    expect(rows[0].lastStatus).toBe('limit')
  })

  it('незаконченная нитка — выше в списке, чем молчащие', () => {
    const rows = threadRows({
      chats: [
        chat({ key: 'agent:zzz', slug: 'zzz', title: 'Молчащая' }),
        chat({ key: 'agent:aaa', slug: 'aaa', title: 'Брошенная', last_status: 'limit' })
      ],
      fleet: null
    })
    expect(rows.map((row) => row.title)).toEqual(['Брошенная', 'Молчащая'])
  })

  it('после ответа владельца «не закончено» больше не про этот ход', () => {
    const rows = threadRows({
      chats: [chat({ busy: true, last_status: 'limit' })],
      fleet: null
    })
    expect(rows[0].state).toBe(STATE_WORKING)
  })
})

describe('честность списка', () => {
  it('пустой снимок — пустой список, а не выдумка', () => {
    const rows = threadRows({ chats: [], fleet: null })
    expect(rows).toEqual([])
  })
  it('нитка без переписки и без сессии закрытию не подлежит — с причиной', () => {
    const row: ThreadRow = {
      key: 'x',
      title: 'Нитка',
      slug: '',
      area: '',
      task: '',
      mode: '',
      modeTitle: '—',
      state: 'не запущена',
      tone: 'muted',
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
      // ⚠️ Промт КАРМАНА #511: у строки нитки появились «где исполняется» и
      // «сколько памяти» — пустые значения означают «не знаем», а не «ноль».
      where: '',
      memoryMb: 0,
      canSend: false,
      desktopKey: '',
      busy: false,
      lastStatus: ''
    }
    const decision = closeDecision(row)
    expect(decision.ok).toBe(false)
    expect(decision.reason).toContain('нечего')
  })
})

describe('живой десктоп владельца (промт КАРМАНА #511)', () => {
  it('сессия живого десктопа — в том же списке, с режимом и местом', () => {
    const rows = threadRows({
      chats: [],
      fleet: null,
      desktop: {
        areas: [],
        desktops: [
          {
            key: 'p-brain2',
            slug: 'brain2',
            title: 'Правлящий',
            folder: 'D:\\valstan\\REPO\\brain_matrica',
            dir: 'C:\\Users\\valstan\\.minimax-areas\\p-brain2',
            registered: true,
            live: true,
            pids: [6212],
            ram_mb: 2287,
            procs: 8,
            workspace: 'D:\\valstan\\REPO\\brain_matrica\\.claude\\worktrees\\manager',
            exists: true,
            sessions: [
              {
                session_id: 'mvs_desktop',
                title: 'Ночная смена',
                status: 'started',
                verdict: 'работает',
                reason: '',
                updated_at_ms: 1
              }
            ]
          }
        ],
        root: 'C:\\Users\\valstan\\.minimax-areas',
        source: 'каталоги данных',
        known: true
      }
    })
    expect(rows).toHaveLength(1)
    const row = rows[0]
    // ⚠️ Режим — «свой десктоп»: это не «вне программы» и не «вкладка».
    expect(row.mode).toBe('desktop')
    expect(row.modeTitle).toBe('свой десктоп')
    expect(row.source).toBe('desktop')
    // ⚠️ «Где исполняется» и «сколько памяти» — то, чего не хватало владельцу.
    expect(row.where).toContain('worktrees')
    expect(row.memoryMb).toBe(2287)
    expect(row.canSend).toBe(true)
    expect(row.desktopKey).toBe('p-brain2')
  })

  it('история живой сессии читается по своему пути', () => {
    const rows = threadRows({
      chats: [],
      fleet: null,
      desktop: {
        areas: [],
        desktops: [
          {
            key: 'p-brain2',
            slug: 'brain2',
            title: '',
            folder: '',
            dir: '',
            registered: true,
            live: true,
            pids: [],
            ram_mb: 0,
            procs: 0,
            workspace: '',
            exists: true,
            sessions: [
              {
                session_id: 'mvs_desktop',
                title: 'Ночная смена',
                status: 'idle',
                verdict: 'готова',
                reason: '',
                updated_at_ms: 1
              }
            ]
          }
        ],
        root: '',
        source: '',
        known: true
      }
    })
    const target = historyTarget(rows[0])
    expect(target.kind).toBe('desktop')
    expect(target.desktopKey).toBe('p-brain2')
    expect(target.sessionId).toBe('mvs_desktop')
  })
})
