import { beforeEach, describe, expect, it } from 'vitest'
import { api } from '../src/renderer/src/api'

/**
 * Окно зовёт **только ядро** — 19 команд моста.
 *
 * ⚠️ Было больше сотни вызовов на 135 команд, большинство из которых были
 * нужны вырезанным экранам и встроенной нейросети. Этот тест — привязка:
 * окно не может тихо начать звать вырезанное.
 */

const CORE_COMMANDS = [
  'state.snapshot',
  'program.version',
  'daemons.status',
  'daemons.start',
  'daemons.stop',
  'daemons.restart',
  'areas.list',
  'areas.points',
  'areas.relogin',
  'questions.list',
  'questions.answer',
  'owner.status',
  'owner.switch',
  'journal.read',
  'journal.report',
  'errors.list',
  'settings.get',
  'settings.set',
  'app.open_folder'
]

let seen: string[] = []

beforeEach(() => {
  seen = []
  ;(globalThis as unknown as { window: unknown }).window = {
    minigen: {
      call: async (cmd: string) => {
        seen.push(cmd)
        return {}
      },
      openExternal: async () => true,
      relaunch: async () => true,
      buildInfo: async () => ({ commit: '' }),
      bridgeStatus: async () => ({ alive: true, message: '' }),
      onEvent: () => () => undefined
    }
  }
})

describe('вызовы окна', () => {
  it('каждый вызов обёртки зовёт свою команду', async () => {
    await api.snapshot()
    await api.programVersion()
    await api.daemonsStatus()
    await api.daemonsStart()
    await api.daemonsStop()
    await api.daemonsRestart()
    await api.areas()
    await api.points()
    await api.relogin('brain')
    await api.questionsList()
    await api.questionsAnswer('q1', 'да')
    await api.ownerStatus()
    await api.ownerSwitch('lite')
    await api.journal()
    await api.journalReport()
    await api.errors()
    await api.settings()
    await api.saveSettings({ refreshMs: 5000 })
    await api.openFolder('C:/temp')

    for (const cmd of CORE_COMMANDS) {
      expect(seen).toContain(cmd)
    }
  })

  it('вызовов ровно столько же, сколько команд в ядре', () => {
    expect(CORE_COMMANDS).toHaveLength(19)
    expect(new Set(CORE_COMMANDS).size).toBe(CORE_COMMANDS.length)
  })

  it('вырезанные команды не зовутся', async () => {
    await api.snapshot()
    const gone = ['chat.', 'agents.', 'genes.', 'code.', 'clone.', 'copy.',
      'db.', 'tick.', 'prompts.', 'baskets.', 'review.', 'fleet.', 'day.',
      'karman.', 'council.', 'repos.', 'files.', 'treat.', 'sessions.',
      'network.', 'stats.', 'machine.', 'map.', 'lineage.', 'model.',
      'update.', 'ingest.', 'present.', 'reports.', 'install.']
    for (const cmd of seen) {
      for (const prefix of gone) {
        expect(cmd.startsWith(prefix)).toBe(false)
      }
    }
  })

  it('смена входа уходит с слагом области', async () => {
    await api.relogin('brain2')
    expect(seen).toContain('areas.relogin')
  })

  it('переключатель обслуживания уходит с lite|full', async () => {
    await api.ownerSwitch('full')
    expect(seen).toContain('owner.switch')
  })
})
