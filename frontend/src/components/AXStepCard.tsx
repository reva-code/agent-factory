import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Box, Check, ChevronDown, ChevronRight, ExternalLink, GitBranch, Pause, Play, Snowflake, Upload, X } from 'lucide-react'
import { useState } from 'react'
import { api, type TaskStep } from '../api'
import { Badge, Button, Card, ErrorText, StatusBadge, clsx } from './ui'

const PHASES: [string, string][] = [
  ['launching', 'Launch'], ['clone', 'Clone repo'], ['claude', 'Agent working'], ['summary', 'Diff'],
  ['ai-review', 'AI review'], ['awaiting_review', 'Your review'], ['commit', 'Commit'], ['push', 'Push'], ['done', 'Done'],
]
const ORDER = PHASES.map(([k]) => k)

function phaseIndex(phase: string) {
  if (phase === 'starting') return 0
  if (phase === 'approved') return ORDER.indexOf('awaiting_review') + 0.5
  const i = ORDER.indexOf(phase)
  return i === -1 ? 0 : i
}

const ACTOR_COLOR: Record<string, string> = { RUNNING: 'emerald', SUSPENDED: 'sky', PAUSED: 'amber', CRASHED: 'rose' }

export function AXStepCard({ taskId, step, agentName }: { taskId: string; step: TaskStep; agentName: string }) {
  const qc = useQueryClient()
  const ax = step.ax!
  const settings = useQuery({ queryKey: ['settings'], queryFn: api.settings })
  const [showDiff, setShowDiff] = useState(true)
  const refresh = () => qc.invalidateQueries({ queryKey: ['task', taskId] })
  const review = useMutation({ mutationFn: (d: 'push' | 'nopush' | 'reject') => api.reviewStep(taskId, step.step_id, d), onSuccess: refresh })
  const action = useMutation({ mutationFn: (a: 'pause' | 'suspend' | 'resume') => api.sandboxAction(taskId, step.step_id, a), onSuccess: refresh })

  const waiting = step.status === 'awaiting_review'
  const live = ['running', 'awaiting_review'].includes(step.status)
  const current = ax.phase === 'failed' || ax.phase === 'rejected' ? -1 : phaseIndex(ax.phase)
  const phases = PHASES.filter(([k]) => ax.push || !['awaiting_review', 'commit', 'push'].includes(k))
  const repoWeb = settings.data ? 'https://' + settings.data.ax.repo.replace(/\.git$/, '') : null

  return (
    <Card title={<span className="flex items-center gap-1.5"><Box className="size-4 text-indigo-500" /> AX sandbox · {agentName}</span>}
      actions={<><span className="font-mono text-xs text-zinc-400">{step.step_id}</span><StatusBadge status={step.status} /></>}>
      <div className="space-y-3 p-4 text-sm">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="font-mono text-zinc-500">{ax.name}</span>
          {ax.actor && <Badge color={ACTOR_COLOR[ax.actor] ?? 'zinc'}>{ax.actor.toLowerCase()}</Badge>}
          {ax.nodes.length > 0 && <span className="text-zinc-500">on {ax.nodes.join(' → ')}</span>}
          <Badge color={ax.push ? 'indigo' : 'zinc'}>{ax.push ? 'push after approval' : 'diff only'}</Badge>
        </div>

        <ol className="flex flex-wrap gap-1">
          {phases.map(([k, label]) => {
            const i = ORDER.indexOf(k)
            const done = current > i || ax.phase === 'done'
            const now = Math.floor(current) === i && ax.phase !== 'done'
            return (
              <li key={k} className={clsx('rounded-md px-1.5 py-0.5 text-[11px]',
                done ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300'
                  : now ? 'bg-indigo-600 text-white' : 'bg-zinc-100 text-zinc-500 dark:bg-zinc-800')}>
                {label}
              </li>
            )
          })}
        </ol>

        {ax.verdict && (
          <p className={clsx('rounded-lg px-3 py-2 text-xs', ax.verdict.toUpperCase().startsWith('APPROVE')
            ? 'bg-emerald-50 text-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-200'
            : 'bg-amber-50 text-amber-800 dark:bg-amber-500/10 dark:text-amber-200')}>
            <b>AI reviewer:</b> {ax.verdict}
          </p>
        )}

        {ax.diff.length > 0 && (
          <div>
            <button onClick={() => setShowDiff(!showDiff)} className="flex items-center gap-1 text-xs font-medium text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200">
              {showDiff ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />} Diff {ax.diffstat && <span className="font-normal">· {ax.diffstat}</span>}
            </button>
            {showDiff && (
              <pre className="mt-1 max-h-72 overflow-auto rounded-lg bg-zinc-950 p-2.5 font-mono text-[11px] leading-relaxed text-zinc-300">
                {ax.diff.map((l, i) => (
                  <div key={i} className={clsx(l.startsWith('+') && !l.startsWith('+++') && 'text-emerald-400',
                    l.startsWith('-') && !l.startsWith('---') && 'text-rose-400', l.startsWith('@@') && 'text-sky-400')}>{l || ' '}</div>
                ))}
              </pre>
            )}
          </div>
        )}

        {waiting && (
          <div className="space-y-2 rounded-lg border border-amber-300 p-3 dark:border-amber-500/40">
            <p className="text-xs text-zinc-600 dark:text-zinc-400">
              The change is ready. The sandbox is {ax.actor === 'SUSPENDED' ? 'suspended to storage (holding no CPU or RAM)' : 'waiting'} until you decide.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="success" onClick={() => review.mutate('push')} loading={review.isPending}><Upload className="size-3.5" /> Approve &amp; push</Button>
              <Button size="sm" onClick={() => review.mutate('nopush')} disabled={review.isPending}><Check className="size-3.5" /> Approve, don't push</Button>
              <Button size="sm" variant="danger" onClick={() => review.mutate('reject')} disabled={review.isPending}><X className="size-3.5" /> Reject</Button>
            </div>
          </div>
        )}

        {live && !waiting && ax.actor && (
          <div className="flex flex-wrap gap-2">
            {ax.actor === 'RUNNING' ? (
              <>
                <Button size="sm" variant="ghost" onClick={() => action.mutate('pause')} loading={action.isPending}><Pause className="size-3.5" /> Pause</Button>
                <Button size="sm" variant="ghost" onClick={() => action.mutate('suspend')} disabled={action.isPending}><Snowflake className="size-3.5" /> Suspend</Button>
              </>
            ) : ['PAUSED', 'SUSPENDED'].includes(ax.actor) ? (
              <Button size="sm" variant="ghost" onClick={() => action.mutate('resume')} loading={action.isPending}><Play className="size-3.5" /> Resume</Button>
            ) : null}
          </div>
        )}

        {ax.pushed && repoWeb && (
          <a href={`${repoWeb}/tree/${ax.pushed.branch}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 text-sm text-indigo-600 hover:underline dark:text-indigo-400">
            <GitBranch className="size-3.5" /> {ax.pushed.branch} <span className="font-mono text-xs">({ax.pushed.sha})</span> <ExternalLink className="size-3" />
          </a>
        )}
        {ax.error && <p className="text-xs text-rose-600 dark:text-rose-400">{ax.error}</p>}
        <ErrorText error={review.error ?? action.error} />
      </div>
    </Card>
  )
}
