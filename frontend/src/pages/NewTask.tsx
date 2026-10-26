import { useMutation, useQuery } from '@tanstack/react-query'
import { ArrowRight, Bot, CheckCircle2, Sparkles, Wand2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { Button, Card, ErrorText, StatusBadge, Textarea, Toggle, fmtCost, timeAgo } from '../components/ui'

const EXAMPLES = [
  'Research the current state of solid-state EV batteries, then write a one-page report and review it for accuracy.',
  'Translate this product description into French: "Our lightweight hiking backpack keeps you dry in any weather."',
  'Write a Python function that checks whether a string is a palindrome, test it on 5 examples, and show the results.',
  'Draft a friendly onboarding email for new users of a budgeting app.',
]

export default function NewTaskPage() {
  const nav = useNavigate()
  const settings = useQuery({ queryKey: ['settings'], queryFn: api.settings })
  const agents = useQuery({ queryKey: ['agents'], queryFn: () => api.agents() })
  const tasks = useQuery({ queryKey: ['tasks', 'recent'], queryFn: () => api.tasks() })
  const [text, setText] = useState('')
  const [approve, setApprove] = useState(false)
  const [push, setPush] = useState(true)
  useEffect(() => {
    if (settings.data) { setApprove(settings.data.require_approval_default); setPush(settings.data.ax.push_default) }
  }, [settings.data])
  const axOn = !!settings.data?.ax.enabled

  const run = useMutation({
    mutationFn: () => api.createTask(text.trim(), approve, axOn ? push : undefined),
    onSuccess: (t) => nav(`/tasks/${t.id}`),
  })
  const submit = () => text.trim().length >= 3 && run.mutate()

  const created = agents.data?.filter((a) => a.created_by === 'super_agent').length ?? 0
  const done = tasks.data?.filter((t) => t.status === 'completed').length ?? 0

  return (
    <div className="mx-auto max-w-4xl space-y-8 px-4 py-8 sm:px-6 sm:py-12">
      <div className="space-y-2 text-center">
        <div className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-3 py-1 text-xs font-medium text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300">
          <Sparkles className="size-3.5" /> Super Agent
        </div>
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">What do you need done?</h1>
        <p className="text-sm text-zinc-500">
          Describe the requirement. The Super Agent analyzes it, reuses the best agents from the repository or creates new ones, and runs them as a team.
        </p>
      </div>

      <Card className="p-4">
        <Textarea
          rows={5}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) submit() }}
          placeholder="e.g. Research X, then write a report and review it…"
          className="resize-y border-0 px-1 text-base shadow-none focus:ring-0"
          autoFocus
        />
        <div className="mt-3 flex flex-col gap-3 border-t border-zinc-100 pt-3 sm:flex-row sm:items-center sm:justify-between dark:border-zinc-800">
          <div className="flex flex-wrap gap-4">
            <Toggle checked={approve} onChange={setApprove} label="Approve plan before executing" />
            {axOn && <Toggle checked={push} onChange={setPush} label="AX agents push after my approval" />}
          </div>
          <div className="flex items-center gap-2">
            <span className="hidden text-xs text-zinc-400 sm:inline">⌘↵</span>
            <Button variant="primary" onClick={submit} loading={run.isPending} disabled={text.trim().length < 3}>
              <Wand2 className="size-4" /> Run
            </Button>
          </div>
        </div>
        <ErrorText error={run.error} />
      </Card>

      <div className="flex flex-wrap justify-center gap-2">
        {EXAMPLES.map((e) => (
          <button key={e} onClick={() => setText(e)}
            className="max-w-xs truncate rounded-full border border-zinc-200 bg-white px-3 py-1.5 text-xs text-zinc-600 hover:border-indigo-300 hover:text-indigo-700 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-400 dark:hover:text-indigo-300">
            {e}
          </button>
        ))}
      </div>

      <div className="grid grid-cols-3 gap-3">
        {[
          { label: 'Agents in repository', value: agents.data?.length ?? '–', icon: Bot },
          { label: 'Created by Super Agent', value: created, icon: Sparkles },
          { label: 'Tasks completed', value: done, icon: CheckCircle2 },
        ].map(({ label, value, icon: Icon }) => (
          <Card key={label} className="p-4">
            <Icon className="mb-2 size-4 text-indigo-500" />
            <div className="text-xl font-semibold">{value}</div>
            <div className="text-xs text-zinc-500">{label}</div>
          </Card>
        ))}
      </div>

      {!!tasks.data?.length && (
        <Card title="Recent tasks" actions={<Link to="/tasks" className="text-xs text-indigo-600 hover:underline dark:text-indigo-400">View all</Link>}>
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {tasks.data.slice(0, 5).map((t) => (
              <li key={t.id}>
                <Link to={`/tasks/${t.id}`} className="flex items-center gap-3 px-4 py-2.5 hover:bg-zinc-50 dark:hover:bg-zinc-800/50">
                  <StatusBadge status={t.status} />
                  <span className="min-w-0 flex-1 truncate text-sm">{t.requirement}</span>
                  <span className="hidden text-xs text-zinc-400 sm:inline">{fmtCost(t.cost_usd)}</span>
                  <span className="text-xs text-zinc-400">{timeAgo(t.created_at)}</span>
                  <ArrowRight className="size-3.5 text-zinc-400" />
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  )
}
