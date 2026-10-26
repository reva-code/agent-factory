import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import type { TaskEvent } from '../api'

// Events that change the task record (refetch it); the rest are rendered straight from the stream.
const STRUCTURAL = new Set([
  'task_status', 'analysis', 'decision', 'plan', 'step_status', 'agent_created', 'approval_required',
  'approval_resolved', 'guard_check', 'ax_status', 'task_end',
])

export function useTaskStream(taskId: string | undefined) {
  const [events, setEvents] = useState<TaskEvent[]>([])
  const [live, setLive] = useState(false)
  const qc = useQueryClient()
  const timer = useRef<number | undefined>(undefined)

  useEffect(() => {
    if (!taskId) return
    setEvents([])
    const seen = new Set<number>()
    const es = new EventSource(`/api/tasks/${taskId}/stream`)
    const refetch = () => {
      window.clearTimeout(timer.current)
      timer.current = window.setTimeout(() => qc.invalidateQueries({ queryKey: ['task', taskId] }), 150)
    }
    es.onopen = () => setLive(true)
    es.onmessage = (m) => {
      const ev: TaskEvent = JSON.parse(m.data)
      if (seen.has(ev.id)) return
      seen.add(ev.id)
      setEvents((prev) => [...prev, ev])
      if (STRUCTURAL.has(ev.type)) refetch()
      if (ev.type === 'agent_created') qc.invalidateQueries({ queryKey: ['agents'] })
      if (ev.type === 'task_end') {
        es.close()
        setLive(false)
        qc.invalidateQueries({ queryKey: ['tasks'] })
      }
    }
    es.onerror = () => setLive(false) // EventSource reconnects with Last-Event-ID automatically
    return () => { es.close(); window.clearTimeout(timer.current) }
  }, [taskId, qc])

  return { events, live }
}
