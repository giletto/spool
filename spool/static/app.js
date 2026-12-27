const sandbox = document.documentElement.hasAttribute('data-sandbox')
  ? await import('./sandbox.js')
  : null
const byId = (id) => document.getElementById(id)
const views = document.querySelectorAll('[data-view]')
const mobile = matchMedia('(max-width: 760px)')
const results = new Map()
let inbox = null
let active = null
let selection = 0
let pendingChoice = null
let poll = 0
let busy = false
let toastTimer
let lastInbox = ''

function element(tag, text = '', className = '') {
  const node = document.createElement(tag)
  node.textContent = text
  node.className = className
  return node
}

function toast(message) {
  byId('toast').hidden = false
  byId('toast').textContent = message
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => (byId('toast').hidden = true), 4200)
}

async function api(path = '', method = 'GET', session) {
  if (sandbox) return sandbox.request({ path, method })
  const headers = { 'X-Spool': '1' }
  if (session) headers['X-Spool-Session'] = session
  const response = await fetch('/api/events' + path, {
    method,
    headers,
    signal: AbortSignal.timeout(15000),
  })
  const value = await response.json()
  if (!response.ok) throw new Error(value.error || 'Request failed')
  return value
}

function stamp(date) {
  return date.slice(11, 19)
}

function badge(code, sent = true, error = null) {
  const type = !sent ? 'new' : !error && code >= 200 && code < 300 ? 'good' : 'bad'
  return element(
    'span',
    sent ? (error && code ? code + ' !' : (code ?? 'Error')) : 'New',
    'badge ' + type,
  )
}

function renderList() {
  const search = byId('query').value.trim().toLowerCase()
  const filter = byId('filter').value
  const matches = []
  for (const event of inbox?.events ?? []) {
    const status = badge(event.last_status, event.attempts > 0, event.last_error)
    if (filter !== 'all' && !status.classList.contains(filter)) continue
    if (!(event.name + ' ' + event.channel).toLowerCase().includes(search)) continue
    const button = element('button', '', 'item')
    button.dataset.id = event.id
    const name = element('strong', event.name)
    name.title = event.name
    button.append(
      name,
      status,
      element('span', '/in/' + event.channel),
      element('time', stamp(event.received_at) + ' UTC'),
    )
    button.setAttribute('aria-pressed', String(active?.id === event.id))
    button.onclick = () => select(event.id, true)
    matches.push(button)
  }
  const focusedId = document.activeElement?.dataset.id
  byId('count').textContent = String(matches.length)
  const empty = inbox?.total ? 'No matches. Try a different filter.' : 'No requests yet.'
  byId('list').replaceChildren(...(matches.length ? matches : [element('p', empty)]))
  if (focusedId) matches.find((b) => b.dataset.id === focusedId)?.focus({ preventScroll: true })
}

function show(view) {
  for (const button of views) {
    const chosen = button.dataset.view === view
    button.setAttribute('aria-pressed', String(chosen))
    byId(button.dataset.view).hidden = !chosen
  }
}

function updateButtons() {
  byId('run').disabled = busy
  byId('replay').disabled = busy || !inbox?.target
  byId('replay').title = inbox?.target
    ? 'Replay to ' + inbox.target
    : 'Start Spool with --target to enable replay'
  byId('remove').disabled = busy
}

function renderExperiment() {
  const result = results.get(active.id)
  const panel = byId('evidence')
  byId('run').querySelector('span').textContent = result ? 'Run again' : 'Run experiment'
  panel.replaceChildren()
  if (!result) {
    const steps = element('ol', '', 'steps')
    for (const [name, description] of [
      ['Deliver', 'Send the captured body to both local handlers.'],
      [
        'Disconnect',
        sandbox
          ? 'Commit each write, then suppress the reply.'
          : 'Commit each write, then close the socket without a reply.',
      ],
      ['Retry', 'Reuse the delivery key. Compare the resulting database rows.'],
    ]) {
      const item = element('li')
      item.append(element('strong', name), element('p', description))
      steps.append(item)
    }
    panel.append(
      steps,
      element(
        'p',
        sandbox
          ? 'Runs in this tab. No webhooks are sent.'
          : 'Isolated local receivers only. Your replay target is excluded.',
      ),
    )
    return
  }
  const grid = element('div', '', 'results')
  for (const run of result.runs) {
    const once = run.mode === 'idempotent'
    const column = element('section', '', once ? 'once' : 'naive')
    const title = element('div', '', 'result-title')
    title.append(
      element('h3', once ? 'Idempotent receiver' : 'Naive receiver'),
      element('strong', run.effects + (run.effects === 1 ? ' effect' : ' effects')),
    )
    column.append(title)
    for (const delivery of run.deliveries) {
      const row = element('div', '', 'delivery' + (delivery.applied ? '' : ' suppressed'))
      const line = element('div')
      const status = element(
        'span',
        delivery.status === null ? 'No response' : 'HTTP ' + delivery.status,
      )
      status.title = delivery.error ?? 'Acknowledged'
      line.append(element('b', delivery.attempt === 1 ? 'First delivery' : 'Retry'), status)
      row.append(
        line,
        element(
          'code',
          (delivery.applied ? 'Inserted' : 'Reused') + ' effect #' + delivery.effect_id,
        ),
        element('small', delivery.duration_ms + ' ms'),
      )
      column.append(row)
    }
    grid.append(column)
  }
  const key = element('div', '', 'key')
  const save = element('button', 'Export JSON', 'quiet')
  save.onclick = () => {
    const link = element('a')
    link.href = URL.createObjectURL(
      new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' }),
    )
    link.download = 'spool-' + result.event_id + '-' + result.key.slice(0, 8) + '.json'
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 1000)
  }
  key.append(element('span', 'Idempotency key'), element('code', result.key), save)
  panel.append(grid, key)
}

function renderHistory() {
  byId('attempts').textContent = String(active.history.length)
  byId('destination').textContent = inbox.target
    ? 'Target · ' + inbox.target
    : 'Start with --target to enable manual replay.'
  const items = active.history.map((item) => {
    const box = element('details')
    const summary = element('summary')
    summary.append(
      badge(item.status, true, item.error),
      element('time', stamp(item.created_at) + ' UTC'),
      element('code', item.duration_ms + ' ms'),
    )
    box.append(
      summary,
      element('p', item.target),
      element('pre', [item.error, item.response].filter(Boolean).join('\n') || 'Empty response'),
    )
    return box
  })
  if (items.length) items[0].open = true
  byId('deliveries').replaceChildren(
    ...(items.length ? items : [element('p', 'No replay attempts yet.')]),
  )
}

function renderDetail() {
  byId('event').hidden = !active
  byId('blank').hidden = !!active
  if (!active) return
  byId('name').textContent = active.name
  byId('number').textContent = '#' + active.id
  byId('method').textContent = active.method
  byId('channel').textContent = '/in/' + active.channel
  byId('stamp').textContent = [
    active.received_at.slice(0, 10),
    stamp(active.received_at) + ' UTC',
    active.size.toLocaleString() + ' B',
    active.content_type,
  ].join(' · ')
  byId('pairs').replaceChildren(
    ...Object.entries(active.headers).flatMap(([key, value]) => [
      element('dt', key),
      element('dd', value),
    ]),
  )
  byId('format').textContent = active.encoding === 'base64' ? 'Binary · Base64' : 'Body · UTF-8'
  byId('payload').textContent = active.body
  byId('pretty').hidden = active.encoding !== 'utf-8' || active.size > 65536
  byId('pretty').setAttribute('aria-pressed', 'false')
  byId('pretty').textContent = 'Format JSON'
  renderExperiment()
  renderHistory()
  updateButtons()
}

async function select(id, navigate = false) {
  const request = ++selection
  pendingChoice = navigate ? id : null
  try {
    const session = inbox.session
    const event = id ? await api('/' + id, 'GET', session) : null
    if (request !== selection) return
    active = event && { ...event, session }
    renderList()
    renderDetail()
    if (navigate) {
      if (mobile.matches) {
        document.body.classList.add('viewing')
        byId('back').focus()
        window.scrollTo(0, 0)
      }
    } else if (!event) document.body.classList.remove('viewing')
  } catch (error) {
    if (request === selection) {
      lastInbox = ''
      toast(error.message)
    }
  } finally {
    if (request === selection) pendingChoice = null
  }
}

async function refresh(force = false) {
  const request = ++poll
  try {
    const data = await api()
    if (request !== poll) return
    byId('status').textContent = sandbox ? 'In this tab' : 'Listening'
    byId('status').classList.add('online')
    byId('mode').hidden = !data.demo
    if (!sandbox)
      byId('storage').textContent = data.demo
        ? 'Demo data disappears when the process stops.'
        : 'This inbox persists in your local SQLite database.'
    const key = JSON.stringify(data)
    if (key === lastInbox && !force) return
    lastInbox = key
    if (inbox && data.session !== inbox.session) {
      results.clear()
      pendingChoice = null
      active = null
      renderDetail()
      byId('prompt').close('no')
      toast('Server restarted. Inbox reloaded.')
    }
    const firstLoad = !inbox
    inbox = data
    for (const id of results.keys()) if (!data.events.some((e) => e.id === id)) results.delete(id)
    const current = data.events.find((e) => e.id === active?.id)
    if (pendingChoice && data.events.some((e) => e.id === pendingChoice)) {
      renderList()
    } else if (!current || current.received_at !== active.received_at) {
      await select(data.events[0]?.id)
      if (sandbox && firstLoad && mobile.matches && active) document.body.classList.add('viewing')
    } else if (force || current.last_attempt_id !== active.last_attempt_id) {
      await select(current.id)
    } else renderList()
    updateButtons()
    sandbox?.ready()
  } catch (error) {
    if (request !== poll) return
    byId('status').textContent = 'Disconnected'
    byId('status').classList.remove('online')
    if (force) toast(error.message)
  }
}

async function perform(action, event) {
  if (busy || !event) return
  busy = true
  updateButtons()
  try {
    const value = await api(
      '/' + event.id + (action ? '/' + action : ''),
      action ? 'POST' : 'DELETE',
      event.session,
    )
    if (inbox.session !== event.session) return
    if (action === 'experiment') {
      results.set(event.id, value)
      if (active?.id === event.id) renderExperiment()
      else toast('Experiment complete for #' + event.id)
    } else {
      if (action === 'replay' && active?.id === event.id) show('history')
      await refresh(true)
      toast(action ? 'Replay recorded for #' + event.id : 'Event deleted')
    }
  } catch (error) {
    toast(error.message)
  } finally {
    busy = false
    updateButtons()
  }
}

function confirmAction(action) {
  const event = active
  const replay = action === 'replay'
  if (replay && inbox.demo) return perform(action, event)
  const dialog = byId('prompt')
  byId('prompt-title').textContent = (replay ? 'Replay' : 'Delete') + ' event #' + event.id + '?'
  byId('message').textContent = replay
    ? 'Send the original body to ' + inbox.target + '? This may repeat a real side effect.'
    : 'The local payload and its replay history will be removed.'
  byId('confirm').textContent = replay ? 'Send once' : 'Delete'
  dialog.returnValue = 'no'
  dialog.onclose = () => {
    if (dialog.returnValue === 'yes') perform(action, event)
  }
  dialog.showModal()
}

// Validate once, then alter whitespace only. Re-serializing would change large
// numeric IDs, decimal precision and repeated fields in the original request.
function formatJson(raw) {
  JSON.parse(raw)
  const tokens = raw.match(/"(?:[^"\\]|\\.)*"|[{}[\],:]|[^\s{}[\],:"]+/gu)
  let depth = 0
  let output = ''
  const newline = () => '\n' + '  '.repeat(depth)
  for (const [index, token] of tokens.entries()) {
    if (token === '[' || token === '{') {
      const next = tokens[index + 1]
      if (next !== ']' && next !== '}') depth++
      output += token + (next === ']' || next === '}' ? '' : newline())
    } else if (token === ']' || token === '}') {
      const prior = tokens[index - 1]
      if (prior !== '[' && prior !== '{') {
        depth--
        output += newline()
      }
      output += token
    } else if (token === ',') output += ',' + newline()
    else output += token === ':' ? ': ' : token
    if (output.length > 1024 * 1024) throw new RangeError()
  }
  return output
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text)
    toast('Copied')
  } catch {
    toast('Clipboard unavailable. Select and copy the text manually.')
  }
}

if (sandbox) {
  sandbox.setup(async (id) => {
    byId('query').value = ''
    byId('filter').value = 'all'
    show('fault')
    await refresh(true)
    await select(id, true)
  })
} else {
  byId('host').textContent = location.host
  byId('sample').textContent =
    'curl -X POST ' +
    location.origin +
    '/in/orders -H \'Content-Type: application/json\' -d \'{"type":"order.created","id":42}\''
  byId('copy-sample').onclick = () => copy(byId('sample').textContent)
  byId('start').onclick = byId('connect').onclick = () => byId('guide').showModal()
}
byId('refresh').onclick = () => refresh(true)
byId('filter').onchange = byId('query').oninput = renderList
byId('run').onclick = () => perform('experiment', active)
byId('replay').onclick = () => confirmAction('replay')
byId('remove').onclick = () => confirmAction('')
byId('copy').onclick = () => copy(byId('payload').textContent)
byId('pretty').onclick = () => {
  const pretty = byId('pretty').getAttribute('aria-pressed') !== 'true'
  try {
    const text = pretty ? formatJson(active.body) : active.body
    byId('payload').textContent = text
    byId('pretty').setAttribute('aria-pressed', String(pretty))
    byId('pretty').textContent = pretty ? 'View raw' : 'Format JSON'
  } catch {
    toast('Cannot format this body as JSON. Showing raw text.')
  }
}
byId('back').onclick = () => {
  document.body.classList.remove('viewing')
  document.querySelector('.item[aria-pressed=true]')?.focus()
}
for (const button of views) button.onclick = () => show(button.dataset.view)
refresh(true)
if (!sandbox)
  setInterval(() => {
    if (!document.hidden && !busy) refresh()
  }, 3000)
