// A single worker processes requests serially. IDs keep overlapping UI requests separate.
export function connect(onFailure) {
  const waiting = new Map()
  let next = 0
  let worker
  let failed = false
  let ready = false
  const message = 'Could not start Python. Check your connection and reload in a modern browser.'
  const timer = setTimeout(stop, 90000)

  function stop() {
    if (failed) return
    failed = true
    clearTimeout(timer)
    worker?.terminate()
    for (const { reject } of waiting.values()) reject(new Error(message))
    waiting.clear()
    onFailure(message)
  }

  try {
    worker = new Worker(new URL('./worker.js', import.meta.url), { type: 'module' })
    worker.onerror = stop
    worker.onmessageerror = stop
    worker.onmessage = ({ data }) => {
      if (data.ready === false) return stop()
      if (data.ready) {
        ready = true
        clearTimeout(timer)
        for (const { task } of waiting.values()) worker.postMessage(task)
        return
      }
      const entry = waiting.get(data.id)
      if (!entry) return
      waiting.delete(data.id)
      if (data.error) entry.reject(new Error(data.error))
      else entry.resolve(data.value)
    }
  } catch {
    stop()
  }

  return (request) =>
    new Promise((resolve, reject) => {
      if (failed) return reject(new Error(message))
      const task = { id: ++next, request }
      waiting.set(task.id, { resolve, reject, task })
      if (ready) worker.postMessage(task)
    })
}
