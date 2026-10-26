import { AlertTriangle, ArrowRight, ChevronDown, ChevronRight, Lightbulb, RotateCcw, Wrench } from 'lucide-react'
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { TaskEvent } from '../api'
import { Markdown } from './Markdown'
import { Badge, agentColor, clsx } from './ui'

export type Names = Record<string, string>

const TYPE_BADGE: Record<string, string> = { request: 'sky', response: 'emerald', handoff: 'violet', info: 'zinc' }

export function displayName(names: Names, id: string | null | undefined) {
  if (!id) return 'Everyone'
  if (id === 'super_agent') return 'Super Agent'
  if (id === 'user') return 'You'
  return names[id] ?? id
}

function Avatar({ id, names }: { id: string; names: Names }) {
  const c = agentColor(id)
  const label = displayName(names, id)
  const initials = id === 'super_agent' ? 'SA' : label.split(/\s+/).map((w) => w[0]).join('').slice(0, 2).toUpperCase()
  return <div className={clsx('flex size-8 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold text-white', c.dot)}>{initials}</div>
}

function Collapsible({ text, limit = 700 }: { text: string; limit?: number }) {
  const [open, setOpen] = useState(false)
  if (text.length <= limit) return <Markdown compact>{text}</Markdown>
  return (
    <div>
      <Markdown compact>{open ? text : text.slice(0, limit) + '…'}</Markdown>
      <button onClick={() => setOpen(!open)} className="mt-1 text-xs font-medium text-indigo-600 hover:underline dark:text-indigo-400">
        {open ? 'Show less' : `Show all (${text.length.toLocaleString()} chars)`}
      </button>
    </div>
  )
}

function ToolRow({ call, result, names }: { call: TaskEvent; result?: TaskEvent; names: Names }) {
  const [open, setOpen] = useState(false)
  const d = call.data
  const c = agentColor(d.agent_id)
  const argPreview = Object.entries(d.args ?? {}).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(', ')
  const isCollab = ['ask_agent', 'delegate_to_agent'].includes(d.tool)
  return (
    <div className="ml-11">
      <button onClick={() => setOpen(!open)} className={clsx('flex w-full items-center gap-2 rounded-lg border px-2.5 py-1.5 text-left text-xs', c.border, c.soft)}>
        {open ? <ChevronDown className="size-3.5 shrink-0" /> : <ChevronRight className="size-3.5 shrink-0" />}
        <Wrench className={clsx('size-3.5 shrink-0', c.text)} />
        <span className={clsx('font-medium', c.text)}>{displayName(names, d.agent_id)}</span>
        <span className="text-zinc-500">{isCollab ? 'used' : 'called'}</span>
        <span className="font-mono font-medium">{d.tool}</span>
        <span className="min-w-0 flex-1 truncate font-mono text-zinc-500">({argPreview})</span>
        {!result && <span className="size-1.5 animate-pulse rounded-full bg-indigo-500" />}
      </button>
      {open && (
        <div className="mt-1 space-y-2 rounded-lg border border-zinc-200 bg-zinc-50 p-2.5 text-xs dark:border-zinc-800 dark:bg-zinc-950">
          <pre className="overflow-x-auto font-mono whitespace-pre-wrap text-zinc-600 dark:text-zinc-400">{JSON.stringify(d.args, null, 2)}</pre>
          {result && (
            <pre className="max-h-80 overflow-auto border-t border-zinc-200 pt-2 font-mono whitespace-pre-wrap dark:border-zinc-800">{result.data.result}</pre>
          )}
        </div>
      )}
    </div>
  )
}

export function Timeline({ events, names }: { events: TaskEvent[]; names: Names }) {
  const results = useMemo(() => {
    const m: Record<string, TaskEvent> = {}
    for (const e of events) if (e.type === 'tool_result') m[e.data.call_id] = e
    return m
  }, [events])
  const ref = useRef<HTMLDivElement>(null)
  const stick = useRef(true)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const onScroll = () => { stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80 }
    el.addEventListener('scroll', onScroll)
    return () => el.removeEventListener('scroll', onScroll)
  }, [])
  useLayoutEffect(() => {
    if (stick.current && ref.current) ref.current.scrollTop = ref.current.scrollHeight
  }, [events.length])

  const items = events.filter((e) => ['message', 'tool_call', 'agent_thought', 'guardrail', 'step_retry', 'task_status', 'synthesizing', 'actor_activity'].includes(e.type)
    && !(e.type === 'actor_activity' && e.data.agent_id === 'super_agent' && e.data.activity !== 'starting'))

  return (
    <div ref={ref} className="h-[calc(100vh-260px)] min-h-[420px] space-y-3 overflow-y-auto p-4">
      {!items.length && <p className="py-12 text-center text-sm text-zinc-500">Waiting for the Super Agent…</p>}
      {items.map((e) => {
        const d = e.data
        switch (e.type) {
          case 'message': {
            const c = agentColor(d.from_agent)
            const kind = d.meta?.kind as string | undefined
            const final = kind === 'final'
            return (
              <div key={e.id} className="flex gap-3">
                <Avatar id={d.from_agent} names={names} />
                <div className="min-w-0 flex-1">
                  <div className="mb-1 flex flex-wrap items-center gap-1.5 text-xs">
                    <span className={clsx('font-semibold', c.text)}>{displayName(names, d.from_agent)}</span>
                    <ArrowRight className="size-3 text-zinc-400" />
                    <span className="font-medium text-zinc-600 dark:text-zinc-400">{displayName(names, d.to_agent)}</span>
                    <Badge color={TYPE_BADGE[d.type]}>{d.type}</Badge>
                    {kind && kind !== 'final' && <Badge color={kind === 'guard' ? 'rose' : undefined}>{kind.replace('_', ' ')}</Badge>}
                    {d.meta?.step_id && <span className="font-mono text-zinc-400">{d.meta.step_id}</span>}
                    <span className="ml-auto text-zinc-400">{new Date(d.timestamp).toLocaleTimeString()}</span>
                  </div>
                  <div className={clsx('rounded-xl rounded-tl-sm border px-3 py-2', final ? 'border-indigo-300 bg-indigo-50/60 dark:border-indigo-500/40 dark:bg-indigo-500/10' : clsx(c.border, c.soft))}>
                    <Collapsible text={d.content} limit={final ? 4000 : 700} />
                  </div>
                </div>
              </div>
            )
          }
          case 'tool_call':
            return <ToolRow key={e.id} call={e} result={results[d.call_id]} names={names} />
          case 'agent_thought':
            return (
              <div key={e.id} className="ml-11 flex gap-2 text-xs text-zinc-500 italic">
                <Lightbulb className="mt-0.5 size-3.5 shrink-0" />
                <span className="line-clamp-3"><span className="font-medium not-italic">{displayName(names, d.agent_id)}:</span> {d.content}</span>
              </div>
            )
          case 'guardrail':
          case 'step_retry':
            return (
              <div key={e.id} className="ml-11 flex items-start gap-2 rounded-lg bg-amber-50 px-2.5 py-1.5 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
                {e.type === 'guardrail' ? <AlertTriangle className="mt-0.5 size-3.5 shrink-0" /> : <RotateCcw className="mt-0.5 size-3.5 shrink-0" />}
                {e.type === 'guardrail' ? `Guardrail (${d.kind}): ${d.message}` : `Retrying ${d.step_id} (attempt ${d.attempt}): ${d.error}`}
              </div>
            )
          case 'actor_activity': {
            const who = displayName(names, d.agent_id)
            const text = { starting: `${who}: starting its AX actor (${d.actor}). First use takes a little longer.`,
              waking: `${who}: waking its AX actor`, working: `${who} is working in its AX actor`,
              idle: `${who}'s AX actor is idle and will be suspended when unused` }[d.activity as string] ?? `${who}: ${d.activity}`
            return (
              <div key={e.id} className="ml-11 flex items-center gap-2 text-xs text-violet-700 dark:text-violet-300">
                <span className="size-1.5 rounded-full bg-current" />{text}
              </div>
            )
          }
          case 'synthesizing':
            return <Divider key={e.id} text="Super Agent is synthesizing the final answer" />
          case 'task_status':
            return <Divider key={e.id} text={`Status → ${String(d.status).replace('_', ' ')}`} />
          default:
            return null
        }
      })}
    </div>
  )
}

function Divider({ text }: { text: string }) {
  return (
    <div className="flex items-center gap-3 text-[11px] font-medium tracking-wide text-zinc-400 uppercase">
      <div className="h-px flex-1 bg-zinc-200 dark:bg-zinc-800" />{text}<div className="h-px flex-1 bg-zinc-200 dark:bg-zinc-800" />
    </div>
  )
}
