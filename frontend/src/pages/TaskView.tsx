import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Ban, Bot, Brain, Check, ChevronDown, ChevronLeft, ChevronRight, CircleCheck, Coins, FileText, GitBranch, Hash, ListChecks, MessagesSquare, Network, OctagonX, Recycle, RotateCcw, ShieldCheck, Sparkles, Timer, X } from 'lucide-react'
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, TERMINAL, type Decision, type GuardResult, type Task, type TaskEvent } from '../api'
import { AXStepCard } from '../components/AXStepCard'
import { Markdown } from '../components/Markdown'
import { OntologyGraph } from '../components/OntologyGraph'
import { Timeline, type Names } from '../components/Timeline'
import { Badge, Button, Card, ErrorText, Input, Modal, Spinner, StatusBadge, agentColor, clsx, fmtCost, fmtDuration, fmtTokens } from '../components/ui'
import { useTaskStream } from '../hooks/useTaskStream'

type Tab = 'timeline' | 'graph' | 'output'

const InteractionGraph = lazy(() => import('../components/InteractionGraph').then((m) => ({ default: m.InteractionGraph })))

export default function TaskViewPage() {
  const { id } = useParams()
  const qc = useQueryClient()
  const nav = useNavigate()
  const task = useQuery({
    queryKey: ['task', id],
    queryFn: () => api.task(id!),
    refetchInterval: (q) => (q.state.data && TERMINAL.includes(q.state.data.status) ? false : 4000),
  })
  const { events, live } = useTaskStream(id)
  const [params] = useSearchParams()
  const [tab, setTab] = useState<Tab>((params.get('tab') as Tab) || 'timeline')
  const userPicked = useRef(params.has('tab'))
  const t = task.data
  const terminal = t ? TERMINAL.includes(t.status) : false

  // When the task finishes, show the output (unless the user already chose a tab).
  useEffect(() => {
    if (t?.status === 'completed' && !userPicked.current && events.some((e) => e.type === 'task_end')) setTab('output')
  }, [t?.status, events])

  const usage = [...events].reverse().find((e) => e.type === 'usage')?.data
  const names: Names = useMemo(() => {
    const n: Names = {}
    if (!t) return n
    for (const [aid, a] of Object.entries(t.agents)) n[aid] = a.name
    for (const d of t.decisions) n[d.agent_id] ??= d.agent_name
    for (const e of events) if (e.type === 'agent_created') n[e.data.agent.id] = e.data.agent.name
    return n
  }, [t, events])

  const rerun = useMutation({ mutationFn: () => api.rerun(id!), onSuccess: (r) => nav(`/tasks/${r.id}`) })
  const cancel = useMutation({ mutationFn: () => api.cancel(id!), onSuccess: () => qc.invalidateQueries({ queryKey: ['task', id] }) })

  // tick the duration while running
  const [, setNow] = useState(0)
  useEffect(() => {
    if (terminal) return
    const i = window.setInterval(() => setNow((x) => x + 1), 1000)
    return () => window.clearInterval(i)
  }, [terminal])

  if (task.isLoading) return <div className="p-10"><Spinner className="mx-auto size-6" /></div>
  if (task.error || !t) return <div className="p-6"><ErrorText error={task.error ?? 'Task not found'} /></div>

  const tokens = usage ? usage.tokens_in + usage.tokens_out : t.tokens_in + t.tokens_out
  const cost = usage ? usage.cost_usd : t.cost_usd

  return (
    <div className="mx-auto max-w-[1600px] space-y-4 px-4 py-5 sm:px-6">
      {/* header */}
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0 space-y-1.5">
          <Link to="/tasks" className="inline-flex items-center gap-1 text-xs text-zinc-500 hover:text-indigo-600 dark:hover:text-indigo-400">
            <ChevronLeft className="size-3.5" /> Task history
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={t.status} />
            {live && <Badge color="indigo"><span className="size-1.5 animate-pulse rounded-full bg-current" /> live</Badge>}
            {t.rerun_of && <Link to={`/tasks/${t.rerun_of}`} className="text-xs text-zinc-500 hover:underline">re-run of {t.rerun_of}</Link>}
            <span className="font-mono text-xs text-zinc-400">{t.id}</span>
          </div>
          <h1 className="text-lg font-semibold leading-snug">{t.requirement}</h1>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <Stat icon={Hash} label="tokens" value={fmtTokens(tokens)} />
          <Stat icon={Coins} label="cost" value={fmtCost(cost)} />
          <Stat icon={Timer} label="time" value={fmtDuration(t.started_at, t.finished_at)} />
          {!terminal && t.status !== 'awaiting_approval' && (
            <Button size="sm" variant="secondary" onClick={() => cancel.mutate()} loading={cancel.isPending}><Ban className="size-3.5" /> Cancel</Button>
          )}
          <Button size="sm" variant="secondary" onClick={() => rerun.mutate()} loading={rerun.isPending}><RotateCcw className="size-3.5" /> Re-run</Button>
        </div>
      </div>

      {t.status === 'awaiting_approval' && t.approval && <ApprovalPanel task={t} />}
      {t.steps.some((st) => st.status === 'awaiting_review') && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-100">
          <b>An AX agent's change is waiting for your review.</b> See its sandbox card below to approve (with or without pushing) or reject it.
        </div>
      )}
      {t.status === 'blocked' && t.error && (
        <div role="alert" className="flex items-start gap-3 rounded-xl border border-rose-300 bg-rose-50 px-4 py-3 text-sm text-rose-800 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-200">
          <OctagonX className="mt-0.5 size-5 shrink-0" />
          <div>
            <div className="font-semibold">Stopped by a content guard</div>
            <p>{t.error}</p>
          </div>
        </div>
      )}
      {t.error && !['completed', 'blocked'].includes(t.status) && <ErrorText error={t.error} />}

      <div className="grid gap-4 lg:grid-cols-12">
        <div className="space-y-4 lg:col-span-5 xl:col-span-4">
          <GuardsCard events={events} />
          <AnalysisCard task={t} />
          <DecisionsCard task={t} />
          <PlanCard task={t} names={names} />
          {t.steps.filter((st) => st.ax).map((st) => (
            <AXStepCard key={st.step_id} taskId={t.id} step={st} agentName={names[st.agent_id] ?? st.agent_id} />
          ))}
        </div>

        <Card className="overflow-hidden lg:col-span-7 xl:col-span-8">
          <div className="flex gap-1 overflow-x-auto border-b border-zinc-100 px-2 pt-2 dark:border-zinc-800">
            {([
              ['timeline', 'Agent messages', MessagesSquare],
              ['graph', 'Interaction graph', Network],
              ['output', 'Final output', FileText],
            ] as const).map(([k, label, Icon]) => (
              <button key={k} onClick={() => { userPicked.current = true; setTab(k) }}
                className={clsx('flex items-center gap-1.5 border-b-2 px-3 py-2 text-sm font-medium whitespace-nowrap',
                  tab === k ? 'border-indigo-600 text-indigo-700 dark:text-indigo-300' : 'border-transparent text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200')}>
                <Icon className="size-4" /> {label}
              </button>
            ))}
          </div>
          {tab === 'timeline' && <Timeline events={events} names={names} />}
          {tab === 'graph' && <Suspense fallback={<div className="p-10"><Spinner className="mx-auto" /></div>}><InteractionGraph task={t} events={events} names={names} /></Suspense>}
          {tab === 'output' && <OutputPanel task={t} />}
        </Card>
      </div>
    </div>
  )
}

function Stat({ icon: Icon, label, value }: { icon: typeof Hash; label: string; value: string }) {
  return (
    <div className="flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs dark:border-zinc-800 dark:bg-zinc-900">
      <Icon className="size-3.5 text-zinc-400" />
      <span className="font-semibold tabular-nums">{value}</span>
      <span className="text-zinc-500">{label}</span>
    </div>
  )
}

function ApprovalPanel({ task }: { task: Task }) {
  const qc = useQueryClient()
  const [comment, setComment] = useState('')
  const act = useMutation({
    mutationFn: (ok: boolean) => (ok ? api.approve(task.id, comment) : api.reject(task.id, comment)),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['task', task.id] }),
  })
  const { plan, new_agents } = task.approval!.payload
  return (
    <Card className="border-amber-300 dark:border-amber-500/40">
      <div className="space-y-3 p-4">
        <div className="flex items-center gap-2 font-semibold text-amber-800 dark:text-amber-200">
          <ListChecks className="size-5" /> The Super Agent is waiting for your approval
        </div>
        <p className="text-sm text-zinc-600 dark:text-zinc-400">
          {plan.steps.length} step(s), strategy <b>{plan.strategy}</b>. {new_agents.length ? `${new_agents.length} new agent(s) will be created and saved:` : 'No new agents need to be created.'}
        </p>
        {!!new_agents.length && (
          <div className="grid gap-2 sm:grid-cols-2">
            {new_agents.map((a) => a && (
              <div key={a.agent_id} className="rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-700">
                <div className="flex items-center gap-1.5 font-medium"><Sparkles className="size-3.5 text-amber-500" />{a.name}</div>
                <p className="mt-0.5 text-xs text-zinc-500">{a.role}</p>
                <div className="mt-2 flex flex-wrap gap-1">{a.skills.map((s) => <Badge key={s} color="indigo">{s}</Badge>)}</div>
                <details className="mt-2 text-xs"><summary className="cursor-pointer text-zinc-500">System prompt</summary><p className="mt-1 whitespace-pre-wrap text-zinc-600 dark:text-zinc-400">{a.system_prompt}</p></details>
              </div>
            ))}
          </div>
        )}
        <div className="flex flex-col gap-2 sm:flex-row">
          <Input value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Optional comment" className="flex-1" />
          <Button variant="success" onClick={() => act.mutate(true)} loading={act.isPending}><Check className="size-4" /> Approve & run</Button>
          <Button variant="danger" onClick={() => act.mutate(false)} disabled={act.isPending}><X className="size-4" /> Reject</Button>
        </div>
        <ErrorText error={act.error} />
      </div>
    </Card>
  )
}

const VERDICT = {
  pass: { icon: CircleCheck, cls: 'text-emerald-600 dark:text-emerald-400', label: 'passed' },
  warn: { icon: AlertTriangle, cls: 'text-amber-600 dark:text-amber-400', label: 'warning' },
  error: { icon: AlertTriangle, cls: 'text-amber-600 dark:text-amber-400', label: "couldn't run" },
  block: { icon: OctagonX, cls: 'text-rose-600 dark:text-rose-400', label: 'blocked' },
} as const

function GuardsCard({ events }: { events: TaskEvent[] }) {
  const checks = events.filter((e) => e.type === 'guard_check').map((e) => e.data as { stage: string; results: GuardResult[] })
  if (!checks.length) return null
  const worst = checks.flatMap((c) => c.results).reduce<'pass' | 'warn' | 'block'>(
    (w, r) => (r.verdict === 'block' ? 'block' : w === 'block' ? w : r.verdict === 'pass' ? w : 'warn'), 'pass')
  return (
    <Card title={<span className="flex items-center gap-1.5"><ShieldCheck className="size-4 text-indigo-500" /> Guards</span>}
      actions={<Badge color={{ pass: 'emerald', warn: 'amber', block: 'rose' }[worst]}>{{ pass: 'all passed', warn: 'warnings', block: 'blocked' }[worst]}</Badge>}>
      <div className="divide-y divide-zinc-100 dark:divide-zinc-800">
        {checks.map((c, i) => (
          <div key={i} className="space-y-1.5 px-4 py-3">
            <div className="text-[11px] font-medium tracking-wide text-zinc-500 uppercase">{c.stage === 'input' ? 'Request' : 'Final answer'}</div>
            {c.results.map((r) => {
              const v = VERDICT[r.verdict]
              return (
                <div key={r.guard_id} className="flex items-start gap-2 text-sm">
                  <v.icon className={clsx('mt-0.5 size-4 shrink-0', v.cls)} />
                  <div className="min-w-0">
                    <span className="font-medium">{r.name}</span> <span className={clsx('text-xs', v.cls)}>{v.label}</span>
                    {r.verdict !== 'pass' && r.reason && <p className="text-xs text-zinc-600 dark:text-zinc-400">{r.reason}</p>}
                  </div>
                </div>
              )
            })}
          </div>
        ))}
      </div>
    </Card>
  )
}

function AnalysisCard({ task }: { task: Task }) {
  const a = task.analysis
  return (
    <Card title={<span className="flex items-center gap-1.5"><Brain className="size-4 text-indigo-500" /> Analysis</span>}
      actions={a && <Badge color={a.mode === 'multi' ? 'violet' : 'sky'}>{a.mode === 'multi' ? 'multi-agent' : 'single agent'}</Badge>}>
      <div className="space-y-2 p-4 text-sm">
        {!a ? (TERMINAL.includes(task.status) ? <p className="text-sm text-zinc-500">Not run.</p> : <Pending text="Analyzing the requirement…" />) : (
          <>
            <p>{a.summary}</p>
            <div className="flex flex-wrap gap-1">{a.capabilities.map((c) => <Badge key={c}>{c}</Badge>)}</div>
            <p className="text-xs text-zinc-500">{a.reasoning}</p>
          </>
        )}
      </div>
    </Card>
  )
}

function DecisionsCard({ task }: { task: Task }) {
  const subs = task.analysis?.subtasks ?? []
  return (
    <Card title={<span className="flex items-center gap-1.5"><Bot className="size-4 text-indigo-500" /> Agent selection</span>}
      actions={task.decisions[0] && <span className="text-xs text-zinc-500">threshold {task.decisions[0].threshold.toFixed(2)}</span>}>
      <div className="divide-y divide-zinc-100 dark:divide-zinc-800">
        {!task.decisions.length && <div className="p-4">{TERMINAL.includes(task.status)
          ? <p className="text-sm text-zinc-500">Not run.</p>
          : <Pending text={task.analysis ? 'Matching agents…' : 'Waiting for analysis…'} />}</div>}
        {task.decisions.map((d) => <DecisionRow key={d.subtask_id} d={d} subtask={subs.find((s) => s.id === d.subtask_id)?.description} />)}
      </div>
    </Card>
  )
}

function DecisionRow({ d, subtask }: { d: Decision; subtask?: string }) {
  const [open, setOpen] = useState(false)
  const [graph, setGraph] = useState(false)
  const reuse = d.action === 'reuse'
  const c = agentColor(d.agent_id)
  return (
    <div className="space-y-2 p-4 text-sm">
      <div className="flex items-center gap-2">
        <span className="font-mono text-xs text-zinc-400">{d.subtask_id}</span>
        {reuse ? <Badge color="emerald"><Recycle className="size-3" /> Reused</Badge> : <Badge color="amber"><Sparkles className="size-3" /> Created</Badge>}
        <Link to={`/agents/${d.agent_id}`} className={clsx('truncate font-medium hover:underline', c.text)}>{d.agent_name}</Link>
      </div>
      {subtask && <p className="line-clamp-2 text-xs text-zinc-500">{subtask}</p>}
      {d.score !== null && <ScoreBar score={d.score} threshold={d.threshold} label={reuse ? 'match score' : 'best existing match'} />}
      <p className="text-xs text-zinc-600 dark:text-zinc-400">{d.reasoning}</p>
      {d.ontology && <OntologyNote o={d.ontology} />}
      {d.ontology && !d.ontology.fallback && (
        <button onClick={() => setGraph(true)} className="flex items-center gap-1 text-xs font-medium text-violet-600 hover:underline dark:text-violet-400">
          <Network className="size-3.5" /> Show how the ontology chose
        </button>
      )}
      <Modal open={graph} onClose={() => setGraph(false)} huge title={<>How the ontology chose <span className="font-normal text-zinc-500">· {d.subtask_id} → {d.agent_name}</span></>}>
        {graph && <OntologyGraph d={d} subtask={subtask} />}
      </Modal>
      {!!d.candidates.length && (
        <div>
          <button onClick={() => setOpen(!open)} className="flex items-center gap-1 text-xs font-medium text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200">
            {open ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />} {d.candidates.length} candidates considered
          </button>
          {open && (
            <table className="mt-2 w-full text-xs">
              <thead className="text-left text-zinc-400"><tr><th className="font-medium">Agent</th><th className="font-medium">Embedding</th><th className="font-medium">LLM score</th></tr></thead>
              <tbody>
                {d.candidates.map((c) => (
                  <tr key={c.agent_id} title={c.reasoning} className="border-t border-zinc-100 dark:border-zinc-800">
                    <td className="py-1 pr-2">{c.name}</td>
                    <td className="py-1 tabular-nums">{c.similarity.toFixed(2)}</td>
                    <td className={clsx('py-1 font-medium tabular-nums', c.score >= d.threshold ? 'text-emerald-600 dark:text-emerald-400' : '')}>{c.score.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  )
}

function OntologyNote({ o }: { o: NonNullable<Decision['ontology']> }) {
  return (
    <div className="space-y-1 rounded-lg border border-violet-200 bg-violet-50/50 p-2 text-xs dark:border-violet-500/30 dark:bg-violet-500/5">
      <div className="flex flex-wrap items-center gap-1">
        <span className="font-medium text-violet-700 dark:text-violet-300">Ontology</span> needs
        {o.required.map((c) => <Link key={c} to={`/ontology?class=${c}`}><Badge color="violet">{c}</Badge></Link>)}
        {o.reasoner && <span className="text-zinc-400">· {o.reasoner} {o.reasoner_ms} ms</span>}
      </div>
      {o.fallback ? <div className="text-amber-700 dark:text-amber-400">Fell back to embedding search: {o.fallback}</div>
        : o.qualified?.length ? (
          <ul className="space-y-0.5 text-zinc-600 dark:text-zinc-400">
            {o.qualified.map((q) => (
              <li key={q.agent_id}><span className="font-medium text-zinc-800 dark:text-zinc-200">{q.name}</span>{' '}
                {q.matches.map((m) => `provides ${m.provided}${m.relation === 'exact' ? '' : ` (${m.relation})`}${m.via.startsWith('skill:') ? ` via ${m.via.slice(6)}` : ''}`).join('; ')}
              </li>
            ))}
          </ul>
        ) : <div className="text-zinc-600 dark:text-zinc-400">No agent in the repository provides this, so a new one is designed.</div>}
    </div>
  )
}

function ScoreBar({ score, threshold, label }: { score: number; threshold: number; label: string }) {
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-[11px] text-zinc-500"><span>{label}</span><span className="font-medium tabular-nums">{score.toFixed(2)}</span></div>
      <div className="relative h-1.5 rounded-full bg-zinc-100 dark:bg-zinc-800">
        <div className={clsx('h-full rounded-full', score >= threshold ? 'bg-emerald-500' : 'bg-amber-500')} style={{ width: `${score * 100}%` }} />
        <div className="absolute -top-0.5 h-2.5 w-0.5 bg-zinc-500" style={{ left: `${threshold * 100}%` }} title={`threshold ${threshold}`} />
      </div>
    </div>
  )
}

function PlanCard({ task, names }: { task: Task; names: Names }) {
  const plan = task.plan
  const stepStatus = (id: string) => task.steps.find((s) => s.step_id === id)?.status ?? 'pending'
  const nested = (id: string) => task.steps.filter((s) => s.parent_step_id === id)
  return (
    <Card title={<span className="flex items-center gap-1.5"><GitBranch className="size-4 text-indigo-500" /> Plan</span>}
      actions={plan && <><Badge color="sky">{plan.strategy}</Badge>{plan.hierarchical && <Badge>delegation on</Badge>}</>}>
      <div className="p-4">
        {!plan ? (TERMINAL.includes(task.status) ? <p className="text-sm text-zinc-500">Not run.</p> : <Pending text="Planning…" />) : (
          <ol className="space-y-3">
            {plan.steps.map((s) => {
              const c = agentColor(s.agent_id)
              return (
                <li key={s.id} className="relative pl-6">
                  <span className={clsx('absolute top-1 left-0 size-3 rounded-full ring-2 ring-white dark:ring-zinc-900', c.dot)} />
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    <span className="font-mono text-zinc-400">{s.id}</span>
                    <span className={clsx('font-semibold', c.text)}>{names[s.agent_id] ?? s.agent_name}</span>
                    <StatusBadge status={stepStatus(s.id)} />
                    {s.depends_on.length > 0 && <span className="text-zinc-400">after {s.depends_on.join(', ')}</span>}
                  </div>
                  <p className="mt-0.5 line-clamp-3 text-xs text-zinc-600 dark:text-zinc-400">{s.instruction}</p>
                  {nested(s.id).map((n) => (
                    <div key={n.step_id} className="mt-1 ml-2 flex items-center gap-1.5 border-l-2 border-violet-300 pl-2 text-xs dark:border-violet-500/50">
                      <span className="font-mono text-zinc-400">{n.step_id}</span>
                      <span className={agentColor(n.agent_id).text}>{names[n.agent_id] ?? n.agent_id}</span>
                      <StatusBadge status={n.status} />
                    </div>
                  ))}
                </li>
              )
            })}
          </ol>
        )}
      </div>
    </Card>
  )
}

function OutputPanel({ task }: { task: Task }) {
  const files = useQuery({ queryKey: ['files', task.id, task.status], queryFn: () => api.files(task.id) })
  return (
    <div className="h-[calc(100vh-260px)] min-h-[420px] space-y-4 overflow-y-auto p-5">
      {task.output ? <Markdown>{task.output}</Markdown>
        : <Pending text={TERMINAL.includes(task.status) ? 'No output.' : 'The final answer appears here when the task finishes.'} />}
      {!!files.data?.length && (
        <div className="border-t border-zinc-100 pt-4 dark:border-zinc-800">
          <h3 className="mb-2 text-xs font-semibold text-zinc-500 uppercase">Files produced</h3>
          <ul className="space-y-1">
            {files.data.map((f) => (
              <li key={f.path}>
                <a href={`/api/tasks/${task.id}/files/${f.path}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 text-sm text-indigo-600 hover:underline dark:text-indigo-400">
                  <FileText className="size-3.5" /> {f.path} <span className="text-xs text-zinc-400">({f.size.toLocaleString()} B)</span>
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

function Pending({ text }: { text: string }) {
  return <p className="flex items-center gap-2 text-sm text-zinc-500"><Spinner /> {text}</p>
}

