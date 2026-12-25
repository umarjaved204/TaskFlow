import { useEffect, useState } from 'react'

type Readiness = {
  status: 'ready' | 'degraded' | 'unavailable'
  postgres: 'up' | 'down'
  redis: 'up' | 'down'
}

async function fetchReadiness(signal: AbortSignal): Promise<Readiness> {
  const response = await fetch('/readyz', { signal })
  // 503 also carries a readiness body: it means Postgres is down.
  if (!response.ok && response.status !== 503) throw new Error(`HTTP ${response.status}`)
  return response.json()
}

export function App() {
  const [readiness, setReadiness] = useState<Readiness>()
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    fetchReadiness(controller.signal)
      .then(setReadiness)
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true)
      })
    return () => controller.abort()
  }, [])

  return (
    <main className="mx-auto max-w-xl p-8">
      <h1 className="text-2xl font-semibold">TaskFlow</h1>
      <p role="status" className="mt-4">
        {failed
          ? 'The API is not reachable.'
          : readiness
            ? `API ${readiness.status}. Postgres ${readiness.postgres}, Redis ${readiness.redis}.`
            : 'Checking the API…'}
      </p>
    </main>
  )
}
