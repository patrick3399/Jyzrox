import { useState, useEffect, useCallback } from 'react'
import { useWsLogs } from '@/lib/ws'
import type { TraceLogEntry } from '@/lib/types'

export function useLogStream() {
  const { lastLogEntry } = useWsLogs()
  const [streamedLogs, setStreamedLogs] = useState<TraceLogEntry[]>([])

  useEffect(() => {
    if (lastLogEntry) {
      setStreamedLogs((prev) => [lastLogEntry, ...prev].slice(0, 500))
    }
  }, [lastLogEntry])

  const clearStream = useCallback(() => setStreamedLogs([]), [])

  return { streamedLogs, clearStream }
}
