import { connect } from './bridge.js'

const get = (id) => document.getElementById(id)
const dialog = get('compose')
export const request = connect((message) => {
  get('startup').hidden = false
  get('progress').textContent = message
  get('reload').hidden = false
  get('connect').disabled = true
  dialog.close()
})

export function setup(onCapture) {
  const source = document.createElement('a')
  source.href = 'https://github.com/giletto/spool'
  source.textContent = 'GitHub ↗'
  get('host').replaceChildren(source)
  get('guide').remove()
  get('empty-title').textContent = 'Your inbox is empty'
  get('empty-message').textContent =
    'Add an event or reload the page to restore the synthetic examples.'
  get('start').textContent = 'New event'
  get('connect').onclick = get('start').onclick = () => {
    get('issue').textContent = ''
    dialog.showModal()
  }
  get('cancel').onclick = () => dialog.close()
  get('compose-form').onsubmit = async (event) => {
    event.preventDefault()
    get('create').disabled = true
    try {
      const { id } = await request({
        path: '/capture',
        method: 'POST',
        channel: get('topic').value,
        body: get('draft').value,
      })
      dialog.close()
      await onCapture(id)
    } catch (error) {
      get('issue').textContent = error.message
    } finally {
      get('create').disabled = false
    }
  }
  document.querySelector('.lab-intro p').textContent =
    'Simulate a lost response after a real SQLite commit. Retry the same payload and compare writes.'
  document.querySelector('.notes p').textContent =
    'This demo runs Python in a web worker. The inbox and example history are synthetic. Replay simulates a 202 response. The experiment uses a fresh SQLite database and withholds the first acknowledgement for each handler. Times measure the database calls in this tab.'
  get('fault').append(get('links').content.cloneNode(true))
  document.querySelector('.retention').textContent = 'Latest 100 events · Reload to reset'
}

export function ready() {
  if (!get('reload').hidden) return
  get('startup').hidden = true
  get('connect').disabled = false
}
