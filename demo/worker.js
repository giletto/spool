// Keep the Python interpreter, SQLite files and application state off the UI thread.
import { loadPyodide } from './runtime/pyodide.mjs'

async function start() {
  const [python, code] = await Promise.all([
    loadPyodide({ indexURL: new URL('./runtime/', self.location.href).href }),
    fetch('./app.zip').then((response) => {
      if (!response.ok) throw new Error('Application archive unavailable')
      return response.arrayBuffer()
    }),
  ])
  python.unpackArchive(code, 'zip', { extractDir: '/home/pyodide' })
  const dispatch = python.runPython('from entry import dispatch\ndispatch')
  self.onmessage = ({ data }) => {
    const { id, request } = data
    try {
      // Only data crosses into Python. Never evaluate visitor input as program text.
      const result = JSON.parse(dispatch(JSON.stringify(request)))
      self.postMessage({ id, ...result })
    } catch {
      self.postMessage({ id, error: 'The operation failed. Check your input or reload to start again.' })
    }
  }
  self.postMessage({ ready: true })
}

start().catch(() => self.postMessage({ ready: false }))
