/**
 * The live pane: `/aftermath` shows what Claude has changed outside the repo,
 * as it happens, with a button to undo each thing.
 *
 * It draws what the command line tool beside it reports, and holds nothing of
 * its own that matters: the ledger is on disk. Claude Code before 2.1.287
 * ignores this file, and the hooks and skills work without it.
 */
import type { EngineInterface, Register, RenderElement } from 'claude-code'

type Item = {
  id: number
  kind: string
  group: string
  label: string
  title: string
  detail: string
  section: 'undo' | 'manual' | 'permanent'
  size: number | null
  command: string
  reason: string | null
  manual: string | null
  /** Only its timing ties it to Claude, so it may be the user's own. */
  unsure?: boolean
}
type Report = { items: Item[]; earlier: number }
type Plan = {
  id: number
  label: string
  title: string
  possible: boolean
  steps: string[]
  warning: string | null
  reason: string | null
  manual: string | null
}
type Outcome = {
  error?: string
  done?: { id: number; title: string }[]
  left?: { id: number; title: string; reason: string }[]
}

const PANE = 'aftermath'
/** Group names that are too long for the pane's first column. */
const SHORT: Record<string, string> = { 'Files and settings': 'Files', 'Runs automatically': 'Automatic' }
/** Tools that can change something outside the repo. */
const CHANGERS = /^(Bash|PowerShell|Monitor|Edit|Write|NotebookEdit|mcp__.+)$/

let report: Report | undefined
let asking: Plan[] | undefined
let isDirect = false // the question came from a command, so there is no list to go back to
let busy = ''
let note = ''
let isOpen = false
let isTicking = false
let isWide = false // every session, not only this one
let isReading = false
let isStale = false

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    // The hooks read this to point at /aftermath in their messages.
    await $.env.set('AFTERMATH_PANE', '1')
    await $.command.register({
      name: 'aftermath',
      description: 'See what Claude changed outside your repo, live, and undo it',
      immediate: true,
    })
    return started
  })

  on('command.run', { command: 'aftermath' }, async ($, e) => {
    const [first, ...rest] = words(e.args)
    if (first === 'undo') return (await question($, rest)) ?? { text: `Type /aftermath:undo ${rest.join(' ')}`.trim() }
    if (first === 'keep' || first === 'show' || first === 'report') return { text: await print($, [first, ...rest, ...(await scope($))]) }
    if (first) return { text: await print($, [first, ...rest]) }
    asking = undefined
    return (await open($)) ? {} : { text: await print($, ['report', ...(await scope($))]) }
  })

  // Esc answers a question with no, as Cancel does.
  on('ui.close', { id: PANE }, async ($, e, next) => {
    if (back($) && e.origin.kind !== 'unload') return { value: undefined }
    isOpen = false
    return next(e)
  })

  // The skills ask Claude to print these. Here they can be answered at once, for no tokens.
  on('command.run', { command: 'aftermath:report' }, async ($, e) => ({ text: await print($, ['report', ...(await scope($)), ...words(e.args)]) }))
  on('command.run', { command: 'aftermath:scan' }, async ($, e) => ({ text: await print($, ['scan', ...words(e.args)]) }))
  on('command.run', { command: 'aftermath:receipt' }, async ($, e) => ({ text: await print($, ['receipt', ...words(e.args)]) }))

  // Without a pane the skill takes over, and the hook asks before anything runs.
  on('command.run', { command: 'aftermath:undo' }, async ($, e, next) => (await question($, words(e.args))) ?? next(e))

  on('tool.call', async ($, e, next) => {
    const result = await next(e)
    if (isOpen && CHANGERS.test(e.tool)) $.clock.after(20, () => refresh($))
    return result
  })

  on('turn.complete', async ($, e, next) => {
    if (isOpen) $.clock.after(20, () => refresh($))
    return next(e)
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const items = report?.items ?? []
    const undoable = items.filter(i => i.section === 'undo')
    const manual = items.filter(i => i.section === 'manual')
    const permanent = items.filter(i => i.section === 'permanent')

    if (busy) {
      return (
        <Box flexDirection="column" paddingX={1}>
          <Text color="claude">{busy}</Text>
        </Box>
      )
    }

    const isNarrow = e.props.bodyColumns < 56

    if (asking) {
      // Every step is listed, however many there are: nobody can agree to what they weren't shown.
      const plans = asking
      const ready = plans.filter(p => p.possible)
      const only = plans.length === 1 ? plans[0] : undefined
      const isLong = plans.flatMap(p => p.steps).length + plans.length - ready.length + 2 > e.props.scroll.bodyRows
      return (
        <Box flexDirection="column" paddingX={1}>
          <Box flexDirection={isNarrow ? 'column' : 'row'} justifyContent="space-between" columnGap={2} marginBottom={1}>
            <Box flexDirection="row" columnGap={1} flexShrink={1} overflow="hidden">
              <Text bold wrap="truncate-end">
                {only ? `Undo ${only.label} ${only.title}?` : `Undo ${count(ready.length)}?`}
              </Text>
              {isLong && <Text color="warning">Scroll to see every step.</Text>}
            </Box>
            <Box flexDirection="row" columnGap={1} flexShrink={0}>
              {ready.length > 0 && (
                <Button key="yes" label="Undo" variant="primary" hotkey="y" autoFocus onPress={() => press($, plans)} />
              )}
              <Button key="no" label="Cancel" hotkey="n" onPress={() => cancel($)} />
              {only && <Button key="keep" label="Keep it" hotkey="k" onPress={() => keep($, only)} />}
            </Box>
          </Box>
          {plans.flatMap(p =>
            lines(p).map(({ text, more }, n) => (
              <Text key={`step-${p.id}-${n}`} wrap="wrap" dimColor={!p.possible}>
                {text}
                {more !== '' && <Text color="warning">{`  ${more}`}</Text>}
              </Text>
            )),
          )}
        </Box>
      )
    }

    // Group names stand in a column of their own. Where there is no room for one, on a line of their own.
    const section = (name: string, color: string, list: Item[], draw: (item: Item) => RenderElement) =>
      list.length > 0 && (
        <Box key={`section-${name}`} flexDirection={isNarrow ? 'column' : 'row'} columnGap={1} marginBottom={isNarrow ? 1 : 0}>
          <Box width={12} flexShrink={0}>
            <Text color={color}>{SHORT[name] ?? name}</Text>
          </Box>
          <Box flexDirection="column" flexGrow={1} flexShrink={1}>
            {list.map(draw)}
          </Box>
        </Box>
      )
    const row = (item: Item) => (
      <Box key={`row-${item.id}`} flexDirection="row" justifyContent="space-between" columnGap={2}>
        <Box flexDirection="row" columnGap={1} flexShrink={1} overflow="hidden">
          <Text bold wrap="truncate-end">
            {item.title}
          </Text>
          <Text dimColor wrap="truncate-end">
            {facts(item)}
          </Text>
        </Box>
        <Button key={`undo-${item.id}`} label={item.kind === 'process' ? 'stop' : 'undo'} onPress={() => consider($, [String(item.id)])} />
      </Box>
    )
    const groups = [...new Set(undoable.map(i => i.group))]
    const sure = undoable.filter(i => !i.unsure)
    const size = bytes(items.reduce((sum, i) => sum + (i.size ?? 0), 0))
    return (
      <Box flexDirection="column" paddingX={1}>
        {note !== '' && (
          <Box marginBottom={1}>
            <Text color="success" wrap="wrap">
              {note}
            </Text>
          </Box>
        )}
        {report === undefined && <Text dimColor>Looking…</Text>}
        {report !== undefined && items.length === 0 && note === '' && (
          <Text dimColor wrap="wrap">
            {isWide ? 'Nothing Claude changed is left on this machine.' : 'Nothing outside the repo has changed. What Claude installs, starts or edits elsewhere will show here.'}
          </Text>
        )}
        {items.length > 0 && (
          <Box key="head" flexDirection="row" justifyContent="space-between" columnGap={2} marginBottom={1}>
            <Box flexDirection="row" columnGap={1} flexShrink={1} overflow="hidden">
              <Text bold>{count(items.length)}</Text>
              <Text dimColor wrap="truncate-end">{`outside your repo${size ? `, ${size}` : ''}`}</Text>
            </Box>
            {sure.length > 1 && (
              <Button key="all" label={`Undo all ${sure.length}`} hotkey="a" onPress={() => consider($, sure.map(i => String(i.id)))} />
            )}
          </Box>
        )}
        {groups.map(group => section(group, 'suggestion', undoable.filter(i => i.group === group), row))}
        {section('Needs you', 'warning', manual, item => (
          <Box key={`row-${item.id}`} flexDirection="column">
            <Text wrap="wrap">{`${item.title}: ${item.reason ?? ''}`}</Text>
            {item.manual !== null && (
              <Button key={`copy-${item.id}`} label={`copy: ${item.manual}`} plain dimColor onPress={press => copy($, item.manual ?? '', press.surface)} />
            )}
          </Box>
        ))}
        {section('Permanent', 'error', permanent.slice(-5), item => (
          <Text key={`row-${item.id}`} dimColor wrap="truncate-end">
            {`${item.label}: ${item.title}`}
          </Text>
        ))}
        {(isWide || (report?.earlier ?? 0) > 0) && (
          <Box marginTop={1}>
            <Button
              key="wide"
              label={isWide ? 'Only this session' : `${report?.earlier} from other sessions`}
              hotkey="o"
              plain
              dimColor
              onPress={() => {
                isWide = !isWide
                note = ''
                return refresh($)
              }}
            />
          </Box>
        )}
      </Box>
    )
  })
}

// -- the command line tool --------------------------------------------------

async function run($: EngineInterface, argv: string[], env: Record<string, string> = {}) {
  const session = { CLAUDECODE: '1', CLAUDE_CODE_SESSION_ID: await $.session.id(), NO_COLOR: '1' }
  return $.process.run([`${$.plugin.root}/scripts/aftermath`, ...argv], { env: { ...session, ...env }, timeoutMs: 600_000 })
}

async function print($: EngineInterface, argv: string[]): Promise<string> {
  const { stdout, stderr } = await run($, argv, { COLUMNS: '100' })
  return stdout.trimEnd() || stderr.trimEnd()
}

/** Opens the pane on the question for these changes, or on the list. Undefined where no pane can be drawn. */
async function question($: EngineInterface, wanted: string[]): Promise<{ text?: string } | undefined> {
  asking = undefined
  if (wanted.length) {
    const { plans, error } = await plan($, wanted)
    if (error) return { text: error }
    if (!plans.some(p => p.possible)) return { text: plans.map(p => `${p.label} ${p.title}: ${p.reason}`).join('\n') || 'There is nothing to undo.' }
    asking = plans
    isDirect = true
  }
  if (await open($)) return {}
  asking = undefined
}

/** Show the pane. False where nothing can draw one. */
async function open($: EngineInterface): Promise<boolean> {
  note = ''
  const { isPlaced } = await $.ui.open({ id: PANE, title: 'Aftermath', focus: true, closeOnEscape: true, rows: 20, columns: 72 })
  if (isPlaced) {
    isOpen = true
    // Not at the start: the desktop app and VS Code join a session that has already begun, and count as not interactive.
    if (!isTicking) $.clock.every(20_000, () => (isOpen ? refresh($) : undefined))
    isTicking = true
    await refresh($)
  }
  return isPlaced
}

async function scope($: EngineInterface): Promise<string[]> {
  return isWide ? ['--all'] : ['--session', await $.session.id()]
}

/** Read the ledger again and redraw. Calls that arrive while one runs share the next. */
async function refresh($: EngineInterface): Promise<void> {
  if (isReading) {
    isStale = true
    return
  }
  isReading = true
  try {
    do {
      isStale = false
      const { stdout } = await run($, ['report', '--json', '--compact', ...(await scope($))])
      report = JSON.parse(stdout) as Report
    } while (isStale)
  } catch (problem) {
    $.ui.log(`aftermath: ${String(problem)}`, { to: 'debug' })
  } finally {
    isReading = false
  }
  draw($)
}

async function plan($: EngineInterface, wanted: string[]): Promise<{ plans: Plan[]; error?: string }> {
  const { stdout, stderr } = await run($, ['undo', '--plan', '--json', ...wanted, ...(await scope($))])
  try {
    const answer = JSON.parse(stdout) as { changes?: Plan[]; error?: string }
    return { plans: answer.changes ?? [], error: answer.error }
  } catch {
    return { plans: [], error: stderr.trim() || 'Aftermath could not read its list of changes.' }
  }
}

async function undo($: EngineInterface, plans: Plan[]): Promise<Outcome> {
  const ready = plans.filter(p => p.possible)
  // The steps that were on screen go along, and nothing else will be carried out.
  const approved = JSON.stringify(Object.fromEntries(ready.map(p => [p.id, p.steps])))
  const { stdout, stderr } = await run($, ['undo', ...ready.map(p => String(p.id)), '--json', ...(await scope($))], { AFTERMATH_CONFIRMED: approved })
  try {
    return JSON.parse(stdout) as Outcome
  } catch {
    return { error: stderr.trim() || 'The undo did not finish.' }
  }
}

// -- presses ----------------------------------------------------------------

/** Take the question back. True where it was asked from the list, which is then shown again. */
function back($: EngineInterface): boolean {
  const hasList = asking !== undefined && !isDirect
  asking = undefined
  if (hasList) draw($)
  return hasList
}

async function cancel($: EngineInterface): Promise<void> {
  if (back($)) return
  isOpen = false
  await $.ui.close({ id: PANE })
}

async function consider($: EngineInterface, ids: string[]): Promise<void> {
  const { plans, error } = await plan($, ids)
  note = error ?? ''
  asking = plans.length ? plans : undefined
  isDirect = false
  if (error) return refresh($)
  draw($)
}

async function press($: EngineInterface, plans: Plan[]): Promise<void> {
  asking = undefined
  busy = 'Undoing…'
  draw($)
  const outcome = await undo($, plans)
  busy = ''
  note = tell(outcome, bytes((report?.items ?? []).reduce((sum, i) => sum + (outcome.done?.some(d => d.id === i.id) ? (i.size ?? 0) : 0), 0)))
  if (!isOpen) $.ui.toast(note)
  await refresh($)
}

async function keep($: EngineInterface, one: Plan): Promise<void> {
  asking = undefined
  await run($, ['keep', String(one.id), '--all'])
  note = `Keeping ${one.title}.`
  await refresh($)
}

async function copy($: EngineInterface, text: string, surface: 'terminal' | 'desktop' | 'vscode' | 'mobile'): Promise<void> {
  const { isCopied } = await $.ui.copy({ text, surface })
  $.ui.toast(isCopied ? 'Copied. Paste it into your own terminal.' : text)
}

function draw($: EngineInterface): void {
  $.ui.invalidate('ui.render')
}

// -- words ------------------------------------------------------------------

function words(args: string): string[] {
  return args.split(/\s+/).filter(Boolean)
}

function count(number: number): string {
  return number === 1 ? '1 change' : `${number} changes`
}

/** What to show for one change: each step, and beside the last one what it takes with it. */
function lines(one: Plan): { text: string; more: string }[] {
  if (one.possible) return one.steps.map((text, n) => ({ text, more: n === one.steps.length - 1 ? (one.warning ?? '') : '' }))
  return [{ text: `${one.title}: left alone, ${one.reason ?? ''}`, more: one.manual ?? '' }]
}

function facts(item: Item): string {
  const kind = item.group === 'Files and settings' || item.kind === 'process' ? '' : item.label
  return [kind, item.detail, bytes(item.size ?? 0)].filter(Boolean).join('  ')
}

function tell(outcome: Outcome, size: string): string {
  if (outcome.error) return outcome.error
  const done = outcome.done ?? []
  const left = outcome.left ?? []
  const what = done.length > 3 ? count(done.length) : done.map(d => d.title).join(', ')
  const first = done.length ? `Undone: ${what}${size ? `, about ${size}` : ''}.` : ''
  return [first, ...left.map(l => `Not undone: ${l.title}, ${l.reason}`)].filter(Boolean).join('\n')
}

function bytes(size: number): string {
  if (size < 1024) return ''
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = size
  for (const unit of units) {
    value /= 1024
    if (value < 1000) return `${value < 10 && (unit === 'GB' || unit === 'TB') ? value.toFixed(1) : Math.round(value)} ${unit}`
  }
  return ''
}
