import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertCircle, Bot, Copy, Pencil, Play, Plus, Search, Sparkles, Trash2, User } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Agent, type AgentIn } from '../api'
import { Badge, Button, Card, Empty, ErrorText, Field, Input, Modal, Select, Spinner, Textarea, agentColor, clsx, shortModel, timeAgo } from '../components/ui'

export default function AgentsPage() {
  const { id } = useParams()
  const nav = useNavigate()
  const [q, setQ] = useState('')
  const [by, setBy] = useState('')
  const [creating, setCreating] = useState(false)
  const agents = useQuery({ queryKey: ['agents', q, by], queryFn: () => api.agents({ q: q || undefined, created_by: by || undefined }) })

  return (
    <div className="mx-auto max-w-7xl space-y-4 px-4 py-6 sm:px-6">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">Agent repository</h1>
          <p className="text-sm text-zinc-500">Reusable agents. The Super Agent searches these before creating new ones.</p>
        </div>
        <Button variant="primary" onClick={() => setCreating(true)}><Plus className="size-4" /> New agent</Button>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row">
        <div className="relative flex-1">
          <Search className="absolute top-2.5 left-3 size-4 text-zinc-400" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by name, role or tag…" className="pl-9" />
        </div>
        <Select value={by} onChange={(e) => setBy(e.target.value)} className="sm:w-52">
          <option value="">All creators</option>
          <option value="user">Created by user</option>
          <option value="super_agent">Created by Super Agent</option>
        </Select>
      </div>

      {agents.isLoading ? <Spinner className="mx-auto mt-10 size-6" />
        : !agents.data?.length ? <Card><Empty icon={<Bot className="size-6" />} title="No agents found" /></Card>
        : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {agents.data.map((a) => <AgentCard key={a.id} a={a} />)}
          </div>
        )}

      {id && <AgentDetail key={id} id={id} onClose={() => nav('/agents')} />}
      <Modal open={creating} onClose={() => setCreating(false)} title="New agent" wide>
        <AgentForm onSaved={(a) => { setCreating(false); nav(`/agents/${a.id}`) }} />
      </Modal>
    </div>
  )
}

function AgentCard({ a }: { a: Agent }) {
  const c = agentColor(a.id)
  return (
    <Link to={`/agents/${a.id}`} className="group block">
      <Card className="h-full p-4 transition-shadow group-hover:shadow-md">
        <div className="flex items-start gap-3">
          <div className={clsx('flex size-9 shrink-0 items-center justify-center rounded-lg text-white', c.dot)}><Bot className="size-4.5" /></div>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              <h3 className="truncate font-semibold">{a.name}</h3>
              <span className="text-xs text-zinc-400">v{a.version}</span>
              {a.runtime === 'ax' && <Badge color="violet" className="shrink-0">AX sandbox</Badge>}
            </div>
            <p className="line-clamp-2 text-xs text-zinc-500">{a.role}</p>
          </div>
          {a.created_by === 'super_agent'
            ? <Badge color="amber" className="shrink-0"><Sparkles className="size-3" /> auto</Badge>
            : <Badge className="shrink-0"><User className="size-3" /> user</Badge>}
        </div>
        <div className="mt-3 flex flex-wrap gap-1">
          {a.skills.map((s) => <Badge key={s.skill_id} color="indigo">{s.name}</Badge>)}
        </div>
        <div className="mt-3 flex items-center gap-3 border-t border-zinc-100 pt-2.5 text-xs text-zinc-500 dark:border-zinc-800">
          <span className="font-mono">{shortModel(a.model)}</span>
          <span>{a.usage_count} runs</span>
          <span>{a.success_rate === null ? '—' : `${Math.round(a.success_rate * 100)}% success`}</span>
          <span className="ml-auto">{timeAgo(a.updated_at)}</span>
        </div>
      </Card>
    </Link>
  )
}

function AgentDetail({ id, onClose }: { id: string; onClose: () => void }) {
  const qc = useQueryClient()
  const nav = useNavigate()
  const [tab, setTab] = useState<'overview' | 'edit' | 'versions' | 'run'>('overview')
  const [viewVersion, setViewVersion] = useState<number | undefined>()
  const agent = useQuery({ queryKey: ['agent', id, viewVersion], queryFn: () => api.agent(id, viewVersion) })
  const versions = useQuery({ queryKey: ['agent-versions', id], queryFn: () => api.agentVersions(id), enabled: tab === 'versions' })
  const refresh = () => { qc.invalidateQueries({ queryKey: ['agents'] }); qc.invalidateQueries({ queryKey: ['agent', id] }); qc.invalidateQueries({ queryKey: ['agent-versions', id] }) }
  const clone = useMutation({ mutationFn: () => api.cloneAgent(id), onSuccess: (a) => { refresh(); nav(`/agents/${a.id}`) } })
  const del = useMutation({ mutationFn: () => api.deleteAgent(id), onSuccess: () => { refresh(); onClose() } })
  const [input, setInput] = useState('')
  const [push, setPush] = useState(true)
  const run = useMutation({ mutationFn: () => api.runAgent(id, input, agent.data?.runtime === 'ax' ? push : undefined), onSuccess: (t) => nav(`/tasks/${t.id}`) })
  const a = agent.data

  return (
    <Modal open onClose={onClose} wide title={a ? <span className="flex items-center gap-2">{a.name}<span className="text-xs font-normal text-zinc-400">v{a.version} of {a.latest_version}</span></span> : 'Agent'}>
      {agent.isLoading ? <Spinner className="mx-auto" /> : agent.error || !a ? <ErrorText error={agent.error ?? 'not found'} /> : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            {(['overview', 'edit', 'versions', 'run'] as const).map((t) => (
              <Button key={t} size="sm" variant={tab === t ? 'primary' : 'ghost'} onClick={() => setTab(t)}>
                {{ overview: 'Overview', edit: <><Pencil className="size-3" /> Edit</>, versions: 'Version history', run: <><Play className="size-3" /> Try it</> }[t]}
              </Button>
            ))}
            <div className="ml-auto flex gap-2">
              <Button size="sm" onClick={() => clone.mutate()} loading={clone.isPending}><Copy className="size-3.5" /> Clone</Button>
              <Button size="sm" variant="danger" onClick={() => confirm(`Delete ${a.name}?`) && del.mutate()} loading={del.isPending}><Trash2 className="size-3.5" /></Button>
            </div>
          </div>

          {viewVersion && (
            <div className="flex items-center gap-2 rounded-lg bg-sky-50 px-3 py-2 text-xs text-sky-800 dark:bg-sky-500/10 dark:text-sky-200">
              Viewing historical version v{viewVersion}. <button className="font-medium underline" onClick={() => setViewVersion(undefined)}>Back to latest</button>
            </div>
          )}

          {tab === 'overview' && (
            <div className="grid gap-4 md:grid-cols-3">
              <div className="space-y-3 md:col-span-2">
                <Info label="Role">{a.role}</Info>
                <Info label="System prompt"><p className="max-h-72 overflow-y-auto rounded-lg bg-zinc-50 p-3 text-sm whitespace-pre-wrap dark:bg-zinc-950">{a.system_prompt || <i className="text-zinc-400">none</i>}</p></Info>
                <Info label="Skills">
                  <ul className="space-y-1">
                    {a.skills.map((s) => (
                      <li key={s.skill_id} className="flex items-center gap-2 text-sm">
                        <Link to={`/skills/${s.skill_id}`} className="font-medium text-indigo-600 hover:underline dark:text-indigo-400">{s.name}</Link>
                        <span className="text-xs text-zinc-400">v{s.version}</span>
                        {s.version < s.latest_version && <span className="flex items-center gap-1 text-xs text-amber-600"><AlertCircle className="size-3" /> v{s.latest_version} available (edit agent to upgrade)</span>}
                      </li>
                    ))}
                    {!a.skills.length && <li className="text-sm text-zinc-400">No skills</li>}
                  </ul>
                </Info>
              </div>
              <div className="space-y-3 text-sm">
                <Info label="Model"><span className="font-mono">{a.model ?? 'default (from settings)'}</span></Info>
                <Info label="Runs">{a.runtime === 'ax'
                  ? <>In an AX sandbox (Claude Code on the team repo) · {a.runtime_config?.cpu ?? '1'} CPU · {a.runtime_config?.memory ?? '1Gi'}</>
                  : 'In the Agent Factory (local)'}</Info>
                <Info label="Temperature">{a.temperature ?? 'model default'}</Info>
                <Info label="Created by">{a.created_by === 'super_agent' ? 'Super Agent' : 'User'}{a.parent_id && <> · cloned from <Link className="text-indigo-600 hover:underline" to={`/agents/${a.parent_id}`}>{a.parent_id}</Link></>}</Info>
                <Info label="Usage">{a.usage_count} runs · {a.success_count} ok · {a.failure_count} failed</Info>
                <Info label="Success rate">{a.success_rate === null ? '—' : `${Math.round(a.success_rate * 100)}%`}</Info>
                <Info label="Tags"><div className="flex flex-wrap gap-1">{a.tags.map((t) => <Badge key={t}>{t}</Badge>)}</div></Info>
                <Info label="Capabilities">
                  <div className="flex flex-wrap gap-1">
                    {a.capability_classes.length ? a.capability_classes.map((c) => <Badge key={c} color="indigo">{c}</Badge>)
                      : <span className="text-zinc-500">none (only what its skills enable)</span>}
                    <Link className="text-xs text-indigo-600 hover:underline dark:text-indigo-400" to={`/ontology?agent=${a.id}`}>in the ontology →</Link>
                  </div>
                </Info>
                <Info label="ID"><span className="font-mono text-xs">{a.id}</span></Info>
                <Info label="A2A endpoint">
                  <span className="font-mono text-xs break-all">http://localhost:8000/a2a/{a.id}</span>
                  <a className="ml-1 text-xs text-indigo-600 hover:underline dark:text-indigo-400" href={`/a2a/${a.id}/.well-known/agent-card.json`} target="_blank" rel="noreferrer">agent card ↗</a>
                </Info>
              </div>
            </div>
          )}
          {tab === 'edit' && <AgentForm agent={a} onSaved={() => { refresh(); setTab('overview'); setViewVersion(undefined) }} />}
          {tab === 'versions' && (
            <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {versions.data?.map((v) => (
                <li key={v.version} className="flex items-center gap-3 py-2 text-sm">
                  <span className="w-10 font-mono text-xs">v{v.version}</span>
                  <span className="flex-1">{v.change_note || <i className="text-zinc-400">no note</i>}<span className="ml-2 text-xs text-zinc-400">{v.skills.map((s) => `${s.skill_id}@${s.version}`).join(', ')}</span></span>
                  <span className="text-xs text-zinc-400">{timeAgo(v.created_at)}</span>
                  <Button size="sm" variant="ghost" onClick={() => { setViewVersion(v.version); setTab('overview') }}>View</Button>
                </li>
              ))}
            </ul>
          )}
          {tab === 'run' && (
            <div className="space-y-3">
              <p className="text-sm text-zinc-500">Run this agent directly on an input, bypassing the Super Agent.</p>
              <Textarea rows={4} value={input} onChange={(e) => setInput(e.target.value)} placeholder="What should it do?" />
              {a.runtime === 'ax' && (
                <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={push} onChange={(e) => setPush(e.target.checked)} /> Push the branch to GitHub after I approve it</label>
              )}
              <Button variant="primary" onClick={() => run.mutate()} loading={run.isPending} disabled={input.trim().length < 3}><Play className="size-4" /> Run</Button>
              <ErrorText error={run.error} />
            </div>
          )}
          <ErrorText error={clone.error ?? del.error} />
        </div>
      )}
    </Modal>
  )
}

function Info({ label, children }: { label: string; children: ReactNode }) {
  return <div><div className="mb-0.5 text-xs font-medium text-zinc-500">{label}</div><div>{children}</div></div>
}

export function AgentForm({ agent, onSaved }: { agent?: Agent; onSaved: (a: Agent) => void }) {
  const skills = useQuery({ queryKey: ['skills'], queryFn: () => api.skills() })
  const models = useQuery({ queryKey: ['models'], queryFn: api.models })
  const [f, setF] = useState({
    name: agent?.name ?? '',
    role: agent?.role ?? '',
    system_prompt: agent?.system_prompt ?? '',
    model: agent?.model ?? '',
    temperature: agent?.temperature?.toString() ?? '',
    tags: agent?.tags.join(', ') ?? '',
    change_note: '',
    runtime: agent?.runtime ?? 'local',
    cpu: agent?.runtime_config?.cpu ?? '1',
    memory: agent?.runtime_config?.memory ?? '1Gi',
  })
  const [picked, setPicked] = useState<Record<string, number | null>>(
    Object.fromEntries((agent?.skills ?? []).map((s) => [s.skill_id, s.version])),
  )
  const [upgrade, setUpgrade] = useState(false)
  const [caps, setCaps] = useState<string[]>(agent?.capability_classes ?? [])
  const onto = useQuery({ queryKey: ['ontology'], queryFn: api.ontology, staleTime: 60_000 })
  const save = useMutation({
    mutationFn: () => {
      const body: AgentIn = {
        name: f.name, role: f.role, system_prompt: f.system_prompt,
        model: f.model || null,
        temperature: f.temperature === '' ? null : Number(f.temperature),
        skills: Object.entries(picked).map(([skill_id, version]) => ({ skill_id, version: upgrade ? null : version })),
        tags: f.tags.split(',').map((t) => t.trim()).filter(Boolean),
        capability_classes: caps,
        change_note: f.change_note,
        runtime: f.runtime as 'local' | 'ax',
        runtime_config: f.runtime === 'ax' ? { cpu: f.cpu, memory: f.memory } : null,
      }
      return agent ? api.updateAgent(agent.id, body) : api.createAgent(body)
    },
    onSuccess: onSaved,
  })
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value })

  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate() }}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name"><Input value={f.name} onChange={set('name')} required /></Field>
        <Field label="Tags" hint="comma separated; used for matching"><Input value={f.tags} onChange={set('tags')} /></Field>
      </div>
      <Field label="Role / description" hint="One sentence. This is what the Super Agent matches against."><Input value={f.role} onChange={set('role')} /></Field>
      <Field label="System prompt"><Textarea rows={6} value={f.system_prompt} onChange={set('system_prompt')} /></Field>
      <Field label="Capabilities (ontology classes)" hint="What kinds of work this agent provides. Used when matching by ontology; skills add the capabilities they enable.">
        <div className="flex flex-wrap items-center gap-1.5">
          {caps.map((c) => (
            <button key={c} type="button" onClick={() => setCaps(caps.filter((x) => x !== c))} title="Remove">
              <Badge color="indigo">{c} ×</Badge>
            </button>
          ))}
          <Select value="" onChange={(e) => e.target.value && setCaps([...caps, e.target.value])} className="w-56">
            <option value="">Add a capability…</option>
            {(onto.data?.classes ?? []).filter((c) => !caps.includes(c.name))
              .sort((x, y) => x.label.localeCompare(y.label))
              .map((c) => <option key={c.name} value={c.name}>{c.label} ({c.name})</option>)}
          </Select>
        </div>
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Model">
          <Select value={f.model} onChange={set('model')}>
            <option value="">Default ({shortModel(models.data?.default_model)})</option>
            {models.data?.models.map((m) => <option key={m} value={m}>{m}</option>)}
          </Select>
        </Field>
        <Field label="Temperature" hint="Ignored by current Claude models (sampling params are fixed)."><Input type="number" step="0.1" min="0" max="2" value={f.temperature} onChange={set('temperature')} placeholder="model default" /></Field>
      </div>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Runs" hint="AX: Claude Code in an isolated AX sandbox on the team's git repository.">
          <Select value={f.runtime} onChange={set('runtime')}>
            <option value="local">In the Agent Factory (local)</option>
            <option value="ax">In an AX sandbox</option>
          </Select>
        </Field>
        {f.runtime === 'ax' && <>
          <Field label="Sandbox CPU"><Input value={f.cpu} onChange={set('cpu')} placeholder="1" /></Field>
          <Field label="Sandbox memory"><Input value={f.memory} onChange={set('memory')} placeholder="1Gi" /></Field>
        </>}
      </div>
      <Field label="Skills">
        <div className="grid max-h-56 gap-1.5 overflow-y-auto rounded-lg border border-zinc-200 p-2 sm:grid-cols-2 dark:border-zinc-700">
          {skills.data?.map((s) => {
            const on = s.id in picked
            return (
              <label key={s.id} className={clsx('flex cursor-pointer items-start gap-2 rounded-md p-1.5 text-sm', on && 'bg-indigo-50 dark:bg-indigo-500/10')}>
                <input type="checkbox" className="mt-0.5" checked={on} onChange={() => {
                  const n = { ...picked }
                  if (on) delete n[s.id]
                  else n[s.id] = null
                  setPicked(n)
                }} />
                <span className="min-w-0">
                  <span className="font-medium">{s.name}</span>
                  <span className="ml-1 text-xs text-zinc-400">{picked[s.id] ? `pinned v${picked[s.id]}` : `v${s.latest_version}`}{s.tool && ' · tool'}</span>
                  <span className="block truncate text-xs text-zinc-500">{s.description}</span>
                </span>
              </label>
            )
          })}
        </div>
      </Field>
      {agent && (
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={upgrade} onChange={(e) => setUpgrade(e.target.checked)} /> Upgrade all skills to their latest version</label>
      )}
      {agent && <Field label="Change note"><Input value={f.change_note} onChange={set('change_note')} placeholder="What changed in this version?" /></Field>}
      <ErrorText error={save.error} />
      <div className="flex justify-end"><Button type="submit" variant="primary" loading={save.isPending}>{agent ? 'Save as new version' : 'Create agent'}</Button></div>
    </form>
  )
}
