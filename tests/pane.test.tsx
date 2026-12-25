import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

const SURFACES = ['terminal', 'desktop', 'vscode', 'mobile'] as const
const PANE = {
  plugin: 'aftermath',
  component: 'Pane',
  requestId: 'aftermath',
  props: { title: 'Aftermath', isFocused: true, bodyColumns: 64, placement: 'dock', scroll: { offset: 0, bodyRows: 30 }, view: {} },
} as const

const change = (id: number, kind: string, title: string, more = {}) => ({
  id, kind, title, group: 'Packages', label: 'npm -g', detail: '1.0.0', section: 'undo', size: 2048, command: `npm i -g ${title}`, reason: null, manual: null, ...more,
})
const COWSAY = change(1, 'npm', 'cowsay')
const SERVER = change(2, 'process', 'node vite', { group: 'Running now', label: 'process', detail: ':5173, up 2h', size: null })
const CORPORATE = change(3, 'apt', 'ffmpeg', { section: 'manual', reason: 'it needs an administrator password', manual: 'sudo apt-get remove ffmpeg' })
const PUSH = change(4, 'remote', 'pushed to origin main', { section: 'permanent', label: 'git', group: 'Left the machine', detail: '' })

type Ran = { words: string[]; env: Record<string, string> }

/** Stands in for the command line tool and the rest of the engine. Returns what was run. */
function machine(on: On, items: object[], { placed = true, earlier = 0, broken = false, clock = mock.clock(on), env = {} as Record<string, string | undefined> } = {}): Ran[] {
  const ran: Ran[] = []
  let left = [...items] as { id: number; title: string }[]
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.id', () => ({ value: 'session-1' }))
  on('env.set', (_, e) => {
    env[e.name] = e.value
    return { value: {} }
  })
  on('command.register', () => ({ value: { command: 'aftermath' } }))
  on('ui.open', () => ({ value: placed ? { isPlaced: true } : { isPlaced: false, reason: 'no panes here' } }))
  on('ui.toast', () => ({ value: undefined }))
  on('ui.log', () => ({ value: undefined }))
  on('tool.call', (_, e, next) => (e.tool === 'AskUserQuestion' ? next(e) : { result: {} }))
  on('process.run', (_, e) => {
    const [, ...words] = e.argv
    ran.push({ words, env: (e.init?.env ?? {}) as Record<string, string> })
    const numbers = words.filter(w => /^\d+$/.test(w)).map(Number)
    let answer: unknown = 'plain text report'
    if (broken) answer = 'Traceback: no'
    else if (words[0] === 'report' && words.includes('--json')) answer = { items: left, earlier }
    else if (words[0] === 'undo' && words.includes('--plan'))
      answer = words.includes('nope')
        ? { error: 'nothing called nope is on the list' }
        : { changes: left.filter(i => numbers.includes(i.id) || words.includes(i.title)).map(i => ({ id: i.id, label: 'npm -g', title: i.title, possible: true, steps: [`npm uninstall -g ${i.title}`], warning: null, reason: null, manual: null })) }
    else if (words[0] === 'undo') {
      answer = { done: left.filter(i => numbers.includes(i.id)), left: [] }
      left = left.filter(i => !numbers.includes(i.id))
    } else if (words[0] === 'keep') left = left.filter(i => !numbers.includes(i.id))
    return { value: { exitCode: 0, stdout: typeof answer === 'string' ? answer : JSON.stringify(answer), stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  return ran
}

const start = { cwd: '/', surface: 'terminal', isInteractive: true } as const
/** What Enter on `/command args` raises. */
const typed = (command: string, args = '') => ({ command, args, origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 100 } }) as const

test('the pane lists what changed, on every surface', async ($, on) => {
  machine(on, [COWSAY, SERVER, CORPORATE, PUSH])
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  for (const surface of SURFACES) {
    const ui = await $.ui.mount({ ...PANE, surface })
    for (const text of ['4 changes', 'outside your repo, 6 KB', /cowsay/, /node vite/, /Running now/, /ffmpeg: it needs an administrator password/, /git: pushed to origin main/])
      expect(await ui.find({ type: 'Text', text })).toBeDefined()
    expect((await ui.find({ key: 'undo-2' }))?.text).toBe('stop')
    expect((await ui.find({ key: 'all' }))?.text).toBe('Undo all 2')
    expect(await ui.find({ key: 'undo-4' })).toBeUndefined()
    await ui.unmount()
  }
})

test('undo all leaves out what may be yours', async ($, on) => {
  const ran = machine(on, [COWSAY, SERVER, change(6, 'container', 'my-db', { group: 'Docker', label: 'container', detail: 'postgres, running, inferred', unsure: true })])
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ key: 'all' }))?.text).toBe('Undo all 2')
  expect(await ui.find({ key: 'undo-6' })).toBeDefined()
  await ui.press({ key: 'all' })
  expect(ran.at(-1)?.words).toEqual(['undo', '--plan', '--json', '1', '2', '--session', 'session-1'])
  await ui.unmount()
})

test('a narrow pane still shows every group', async ($, on) => {
  machine(on, [COWSAY, SERVER, change(5, 'file', '~/.zshrc', { group: 'Files and settings', label: 'file', detail: '+1 -0 lines', size: null })])
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  const ui = await $.ui.mount({ ...PANE, surface: 'mobile', props: { ...PANE.props, bodyColumns: 38 } })
  for (const text of ['Running now', 'Packages', 'Files', '~/.zshrc', '+1 -0 lines']) expect(await ui.find({ type: 'Text', text })).toBeDefined()
  await ui.unmount()
})

test('undo shows the exact step first, then runs it', async ($, on) => {
  const ran = machine(on, [COWSAY, SERVER])
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'undo-1' })
  expect(await ui.find({ type: 'Text', text: 'npm uninstall -g cowsay' })).toBeDefined()
  expect(ran.some(r => r.words[0] === 'undo' && !r.words.includes('--plan'))).toBe(false)
  await ui.press({ key: 'yes' })
  const undone = ran.filter(r => r.words[0] === 'undo' && !r.words.includes('--plan'))
  expect(undone.map(r => r.words)).toEqual([['undo', '1', '--json', '--session', 'session-1']])
  expect(undone[0]?.env.AFTERMATH_CONFIRMED).toBe('{"1":["npm uninstall -g cowsay"]}')
  expect(await ui.find({ type: 'Text', text: 'Undone: cowsay, about 2 KB.' })).toBeDefined()
  expect(await ui.find({ key: 'undo-1' })).toBeUndefined()
  await ui.unmount()
})

test('cancel changes nothing', async ($, on) => {
  const ran = machine(on, [COWSAY, SERVER])
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'all' })
  expect(await ui.find({ type: 'Text', text: 'Undo 2 changes?' })).toBeDefined()
  await ui.press({ key: 'no' })
  expect(ran.some(r => r.env.AFTERMATH_CONFIRMED !== undefined)).toBe(false)
  expect(await ui.find({ key: 'undo-1' })).toBeDefined()
  await ui.unmount()
})

test('cancel closes a question that came from a command', async ($, on) => {
  let closed = 0
  on('ui.close', () => {
    closed += 1
    return { value: undefined }
  })
  const ran = machine(on, [COWSAY, SERVER])
  await $.session.start(start)
  await $.command.run(typed('aftermath', 'undo cowsay'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'no' })
  expect(closed).toBe(1)
  await $.command.run(typed('aftermath'))
  await ui.press({ key: 'undo-1' })
  await ui.press({ key: 'no' })
  expect(closed).toBe(1)
  expect(await ui.find({ key: 'undo-1' })).toBeDefined()
  expect(ran.some(r => r.env.AFTERMATH_CONFIRMED !== undefined)).toBe(false)
  await ui.unmount()
})

test('only an undo that was approved carries the approval', async ($, on) => {
  const ran = machine(on, [COWSAY, SERVER], { earlier: 3 })
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'wide' })
  await ui.press({ key: 'undo-1' })
  await ui.press({ key: 'keep' })
  await $.command.run(typed('aftermath:report'))
  expect(ran.some(r => r.env.AFTERMATH_CONFIRMED !== undefined)).toBe(false)
  expect(ran.some(r => r.words[0] === 'report' && r.words.includes('--all'))).toBe(true)
  expect(ran.some(r => r.words[0] === 'keep' && r.words[1] === '1')).toBe(true)
  await ui.unmount()
})

test('a step for the user can be copied', async ($, on) => {
  machine(on, [CORPORATE])
  const copied: string[] = []
  on('ui.copy', (_, e) => {
    copied.push(e.text)
    return { value: { isCopied: true } }
  })
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'copy-3' })
  expect(copied).toEqual(['sudo apt-get remove ffmpeg'])
  await ui.unmount()
})

test('it reads again only while it is open', async ($, on) => {
  const ran = machine(on, [])
  await $.session.start(start)
  await $.tool.call({ tool: 'Bash', command: 'npm i -g cowsay' })
  expect(ran.length).toBe(0)
  await $.command.run(typed('aftermath'))
  expect(ran.length).toBe(1)
})

test('in the desktop app and VS Code, which join after the start', async ($, on) => {
  const clock = mock.clock(on)
  const env: Record<string, string | undefined> = {}
  const ran = machine(on, [SERVER], { clock, env })
  await $.session.start({ cwd: '/', surface: null, isInteractive: false })
  expect(env.AFTERMATH_PANE).toBe('1')
  await clock.advance(60_000)
  expect(ran.length).toBe(0)
  await $.command.run(typed('aftermath'))
  await $.command.run(typed('aftermath'))
  const before = ran.length
  await clock.advance(20_000)
  expect(ran.length).toBe(before + 1)
})

test('where no pane can be drawn, the report is printed', async ($, on) => {
  machine(on, [COWSAY], { placed: false })
  await $.session.start({ ...start, isInteractive: false })
  expect(await $.command.run(typed('aftermath'))).toEqual({ text: 'plain text report' })
})

test('undo by name goes straight to the question', async ($, on) => {
  const ran = machine(on, [COWSAY, SERVER])
  await $.session.start(start)
  expect(await $.command.run(typed('aftermath:undo', 'nope'))).toEqual({ text: 'nothing called nope is on the list' })
  await $.command.run(typed('aftermath:undo', 'cowsay'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: 'Undo npm -g cowsay?' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: 'npm uninstall -g cowsay' })).toBeDefined()
  expect(ran.some(r => r.env.AFTERMATH_CONFIRMED !== undefined)).toBe(false)
  await ui.press({ key: 'yes' })
  expect(await ui.find({ type: 'Text', text: 'Undone: cowsay, about 2 KB.' })).toBeDefined()
  await ui.unmount()
})

test('a word after /aftermath', async ($, on) => {
  const ran = machine(on, [COWSAY, SERVER])
  await $.session.start(start)
  expect(await $.command.run(typed('aftermath', 'doctor'))).toEqual({ text: 'plain text report' })
  expect(ran.at(-1)?.words).toEqual(['doctor'])
  await $.command.run(typed('aftermath', 'keep 2'))
  expect(ran.at(-1)?.words).toEqual(['keep', '2', '--session', 'session-1'])
  await $.command.run(typed('aftermath', 'undo cowsay'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: 'Undo npm -g cowsay?' })).toBeDefined()
  expect(ran.some(r => r.env.AFTERMATH_CONFIRMED !== undefined)).toBe(false)
  await ui.unmount()
})

test('every step is listed, however many there are', async ($, on) => {
  const many = Array.from({ length: 40 }, (_, n) => change(n + 1, 'npm', `tool-${n + 1}`))
  machine(on, many)
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'all' })
  for (const { title } of many) expect(await ui.find({ type: 'Text', text: `npm uninstall -g ${title}` })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: 'Scroll to see every step.' })).toBeDefined()
  await ui.unmount()
})

test('without a pane, the skill takes over', async ($, on) => {
  const ran = machine(on, [COWSAY], { placed: false })
  on('command.run', { command: 'aftermath:undo' }, () => ({ text: 'the skill' }))
  await $.session.start({ ...start, isInteractive: false })
  expect(await $.command.run(typed('aftermath:undo', 'cowsay'))).toEqual({ text: 'the skill' })
  expect(ran.some(r => r.env.AFTERMATH_CONFIRMED !== undefined)).toBe(false)
})

test('a broken tool is reported, not thrown', async ($, on) => {
  machine(on, [COWSAY], { broken: true })
  await $.session.start(start)
  await $.command.run(typed('aftermath'))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text' })).toBeDefined()
  await ui.unmount()
  expect(await $.command.run(typed('aftermath:undo', 'cowsay'))).toEqual({ text: 'Aftermath could not read its list of changes.' })
})
