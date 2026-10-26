import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { History as HistoryIcon, RotateCcw, Search } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { Button, Card, Empty, Input, Select, Spinner, StatusBadge, fmtCost, fmtDuration, fmtTokens, timeAgo } from '../components/ui'

const STATUSES = ['', 'completed', 'failed', 'blocked', 'running', 'awaiting_approval', 'rejected', 'cancelled']

export default function HistoryPage() {
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const nav = useNavigate()
  const qc = useQueryClient()
  const tasks = useQuery({
    queryKey: ['tasks', q, status],
    queryFn: () => api.tasks({ q: q || undefined, status: status || undefined }),
    refetchInterval: 5000,
  })
  const agents = useQuery({ queryKey: ['agents'], queryFn: () => api.agents() })
  const names = Object.fromEntries((agents.data ?? []).map((a) => [a.id, a.name]))
  const rerun = useMutation({
    mutationFn: api.rerun,
    onSuccess: (t) => { qc.invalidateQueries({ queryKey: ['tasks'] }); nav(`/tasks/${t.id}`) },
  })

  return (
    <div className="mx-auto max-w-6xl space-y-4 px-4 py-6 sm:px-6">
      <h1 className="text-xl font-semibold">Task history</h1>
      <div className="flex flex-col gap-2 sm:flex-row">
        <div className="relative flex-1">
          <Search className="absolute top-2.5 left-3 size-4 text-zinc-400" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search requirements…" className="pl-9" />
        </div>
        <Select value={status} onChange={(e) => setStatus(e.target.value)} className="sm:w-48">
          {STATUSES.map((s) => <option key={s} value={s}>{s ? s.replace('_', ' ') : 'All statuses'}</option>)}
        </Select>
      </div>
      <Card>
        {tasks.isLoading ? <div className="p-8"><Spinner className="mx-auto" /></div>
          : !tasks.data?.length ? <Empty icon={<HistoryIcon className="size-6" />} title="No tasks yet" />
          : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="border-b border-zinc-100 text-left text-xs text-zinc-500 dark:border-zinc-800">
                  <tr>
                    <th className="px-4 py-2 font-medium">Requirement</th>
                    <th className="px-4 py-2 font-medium">Status</th>
                    <th className="hidden px-4 py-2 font-medium md:table-cell">Agents</th>
                    <th className="hidden px-4 py-2 font-medium sm:table-cell">Tokens</th>
                    <th className="hidden px-4 py-2 font-medium sm:table-cell">Cost</th>
                    <th className="hidden px-4 py-2 font-medium md:table-cell">Duration</th>
                    <th className="px-4 py-2 font-medium">Created</th>
                    <th />
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                  {tasks.data.map((t) => (
                    <tr key={t.id} onClick={() => nav(`/tasks/${t.id}`)} title="Open messages, graph and output"
                      className="group cursor-pointer hover:bg-zinc-50 dark:hover:bg-zinc-800/40">
                      <td className="max-w-md px-4 py-2.5">
                        <Link to={`/tasks/${t.id}`} onClick={(e) => e.stopPropagation()}
                          className="line-clamp-2 group-hover:text-indigo-600 dark:group-hover:text-indigo-400">{t.requirement}</Link>
                        {t.rerun_of && <span className="text-xs text-zinc-400">re-run</span>}
                      </td>
                      <td className="px-4 py-2.5"><StatusBadge status={t.status} /></td>
                      <td className="hidden px-4 py-2.5 text-xs text-zinc-500 md:table-cell">{t.agent_ids.map((id) => names[id] ?? id).join(', ')}</td>
                      <td className="hidden px-4 py-2.5 text-xs text-zinc-500 tabular-nums sm:table-cell">{fmtTokens(t.tokens_in + t.tokens_out)}</td>
                      <td className="hidden px-4 py-2.5 text-xs text-zinc-500 tabular-nums sm:table-cell">{fmtCost(t.cost_usd)}</td>
                      <td className="hidden px-4 py-2.5 text-xs text-zinc-500 md:table-cell">{fmtDuration(t.started_at, t.finished_at)}</td>
                      <td className="px-4 py-2.5 text-xs whitespace-nowrap text-zinc-500">{timeAgo(t.created_at)}</td>
                      <td className="px-4 py-2.5">
                        <Button size="sm" variant="ghost" onClick={(e) => { e.stopPropagation(); rerun.mutate(t.id) }} title="Re-run"><RotateCcw className="size-3.5" /></Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </Card>
    </div>
  )
}
