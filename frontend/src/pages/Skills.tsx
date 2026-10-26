import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Pencil, Plus, Puzzle, Search, Trash2, Wrench } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Skill, type SkillIn } from '../api'
import { Badge, Button, Card, Empty, ErrorText, Field, Input, Modal, Select, Spinner, Textarea } from '../components/ui'

export default function SkillsPage() {
  const { id } = useParams()
  const nav = useNavigate()
  const [q, setQ] = useState('')
  const [creating, setCreating] = useState(false)
  const skills = useQuery({ queryKey: ['skills', q], queryFn: () => api.skills(q || undefined) })

  return (
    <div className="mx-auto max-w-6xl space-y-4 px-4 py-6 sm:px-6">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">Skill repository</h1>
          <p className="text-sm text-zinc-500">Reusable capabilities: prompt instructions plus an optional tool. Editing a skill creates a new version.</p>
        </div>
        <Button variant="primary" onClick={() => setCreating(true)}><Plus className="size-4" /> New skill</Button>
      </div>
      <div className="relative">
        <Search className="absolute top-2.5 left-3 size-4 text-zinc-400" />
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search skills…" className="pl-9" />
      </div>
      <Card>
        {skills.isLoading ? <div className="p-8"><Spinner className="mx-auto" /></div>
          : !skills.data?.length ? <Empty icon={<Puzzle className="size-6" />} title="No skills found" />
          : (
            <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {skills.data.map((s) => (
                <li key={s.id}>
                  <Link to={`/skills/${s.id}`} className="flex flex-col gap-1 px-4 py-3 hover:bg-zinc-50 sm:flex-row sm:items-center sm:gap-4 dark:hover:bg-zinc-800/40">
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <span className="font-medium">{s.name}</span>
                        <span className="font-mono text-xs text-zinc-400">{s.id} · v{s.latest_version}</span>
                        {s.tool && <Badge color="violet"><Wrench className="size-3" /> {s.tool.name}</Badge>}
                      </div>
                      <p className="truncate text-sm text-zinc-500">{s.description}</p>
                    </div>
                    <div className="flex flex-wrap gap-1">{s.tags.slice(0, 4).map((t) => <Badge key={t}>{t}</Badge>)}</div>
                    <span className="w-24 text-xs text-zinc-500 sm:text-right">used by {s.used_by} agent{s.used_by === 1 ? '' : 's'}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
      </Card>
      {id && <SkillDetail key={id} id={id} onClose={() => nav('/skills')} />}
      <Modal open={creating} onClose={() => setCreating(false)} title="New skill" wide>
        <SkillForm onSaved={(s) => { setCreating(false); nav(`/skills/${s.id}`) }} />
      </Modal>
    </div>
  )
}

function SkillDetail({ id, onClose }: { id: string; onClose: () => void }) {
  const qc = useQueryClient()
  const [tab, setTab] = useState<'overview' | 'edit' | 'versions'>('overview')
  const skill = useQuery({ queryKey: ['skill', id], queryFn: () => api.skill(id) })
  const users = useQuery({ queryKey: ['skill-agents', id], queryFn: () => api.skillAgents(id) })
  const versions = useQuery({ queryKey: ['skill-versions', id], queryFn: () => api.skillVersions(id), enabled: tab === 'versions' })
  const [shown, setShown] = useState<Skill | null>(null)
  const refresh = () => ['skills', 'skill', 'skill-versions', 'agents'].forEach((k) => qc.invalidateQueries({ queryKey: [k] }))
  const del = useMutation({ mutationFn: () => api.deleteSkill(id), onSuccess: () => { refresh(); onClose() } })
  const s = shown ?? skill.data

  return (
    <Modal open onClose={onClose} wide title={s ? <span>{s.name} <span className="text-xs font-normal text-zinc-400">v{s.version} of {s.latest_version}</span></span> : 'Skill'}>
      {!s ? <Spinner className="mx-auto" /> : (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-2">
            {(['overview', 'edit', 'versions'] as const).map((t) => (
              <Button key={t} size="sm" variant={tab === t ? 'primary' : 'ghost'} onClick={() => setTab(t)}>
                {{ overview: 'Overview', edit: <><Pencil className="size-3" /> Edit</>, versions: 'Version history' }[t]}
              </Button>
            ))}
            <Button size="sm" variant="danger" className="ml-auto" onClick={() => confirm(`Delete skill ${s.name}?`) && del.mutate()}><Trash2 className="size-3.5" /></Button>
          </div>
          {shown && <div className="rounded-lg bg-sky-50 px-3 py-2 text-xs text-sky-800 dark:bg-sky-500/10 dark:text-sky-200">Viewing v{shown.version}. <button className="font-medium underline" onClick={() => setShown(null)}>Back to latest</button></div>}
          {tab === 'overview' && (
            <div className="space-y-4">
              <p className="text-sm">{s.description}</p>
              <div className="flex flex-wrap gap-1">{s.tags.map((t) => <Badge key={t}>{t}</Badge>)}</div>
              <div>
                <h4 className="mb-1 text-xs font-medium text-zinc-500">Instructions (added to the agent's system prompt)</h4>
                <p className="rounded-lg bg-zinc-50 p-3 text-sm whitespace-pre-wrap dark:bg-zinc-950">{s.instructions || <i className="text-zinc-400">none</i>}</p>
              </div>
              <div>
                <h4 className="mb-1 text-xs font-medium text-zinc-500">Tool {s.tool_impl && <span className="font-mono">→ {s.tool_impl}()</span>}</h4>
                {s.tool ? <pre className="max-h-64 overflow-auto rounded-lg bg-zinc-50 p-3 font-mono text-xs dark:bg-zinc-950">{JSON.stringify(s.tool, null, 2)}</pre>
                  : <p className="text-sm text-zinc-400">Instruction-only skill (no tool).</p>}
              </div>
              <div>
                <h4 className="mb-1 text-xs font-medium text-zinc-500">Used by</h4>
                <div className="flex flex-wrap gap-2">
                  {users.data?.map((u) => <Link key={u.agent_id} to={`/agents/${u.agent_id}`} className="text-sm text-indigo-600 hover:underline dark:text-indigo-400">{u.name} <span className="text-xs text-zinc-400">(pins v{u.skill_version})</span></Link>)}
                  {!users.data?.length && <span className="text-sm text-zinc-400">No agents use this skill.</span>}
                </div>
              </div>
            </div>
          )}
          {tab === 'edit' && skill.data && <SkillForm skill={skill.data} onSaved={() => { refresh(); setTab('overview') }} />}
          {tab === 'versions' && (
            <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {versions.data?.map((v) => (
                <li key={v.version} className="flex items-center gap-3 py-2 text-sm">
                  <span className="w-10 font-mono text-xs">v{v.version}</span>
                  <span className="flex-1">{v.change_note || <i className="text-zinc-400">no note</i>}</span>
                  <Button size="sm" variant="ghost" onClick={() => { setShown(v); setTab('overview') }}>View</Button>
                </li>
              ))}
            </ul>
          )}
          <ErrorText error={del.error} />
        </div>
      )}
    </Modal>
  )
}

export function SkillForm({ skill, onSaved }: { skill?: Skill; onSaved: (s: Skill) => void }) {
  const impls = useQuery({ queryKey: ['tool-impls'], queryFn: api.toolImpls })
  const [f, setF] = useState({
    id: '', name: skill?.name ?? '', description: skill?.description ?? '', tags: skill?.tags.join(', ') ?? '',
    instructions: skill?.instructions ?? '', tool_impl: skill?.tool_impl ?? '',
    tool: skill?.tool ? JSON.stringify(skill.tool, null, 2) : '', change_note: '',
  })
  const [jsonErr, setJsonErr] = useState('')
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value })
  const save = useMutation({
    mutationFn: () => {
      let tool = null
      if (f.tool_impl) {
        try { tool = JSON.parse(f.tool) } catch (e) { setJsonErr(String(e)); throw new Error('Tool definition is not valid JSON') }
      }
      const body: SkillIn = {
        id: skill ? undefined : f.id || null, name: f.name, description: f.description,
        tags: f.tags.split(',').map((t) => t.trim()).filter(Boolean), instructions: f.instructions,
        tool_impl: f.tool_impl || null, tool, change_note: f.change_note,
      }
      return skill ? api.updateSkill(skill.id, body) : api.createSkill(body)
    },
    onSuccess: onSaved,
  })

  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); setJsonErr(''); save.mutate() }}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name"><Input value={f.name} onChange={set('name')} required /></Field>
        {!skill && <Field label="ID (optional)" hint="lowercase, e.g. legal_research"><Input value={f.id} onChange={set('id')} pattern="[a-z0-9_\-]{2,64}" /></Field>}
        <Field label="Tags" hint="comma separated"><Input value={f.tags} onChange={set('tags')} /></Field>
      </div>
      <Field label="Description"><Input value={f.description} onChange={set('description')} /></Field>
      <Field label="Instructions" hint="Prompt fragment teaching the agent how to use this skill."><Textarea rows={4} value={f.instructions} onChange={set('instructions')} /></Field>
      <Field label="Tool implementation" hint="Bind to a built-in Python tool, or leave empty for an instruction-only skill.">
        <Select value={f.tool_impl} onChange={(e) => {
          const impl = impls.data?.find((i) => i.id === e.target.value)
          setF({ ...f, tool_impl: e.target.value, tool: impl?.default_tool ? JSON.stringify(impl.default_tool, null, 2) : f.tool })
        }}>
          <option value="">None (instructions only)</option>
          {impls.data?.map((i) => <option key={i.id} value={i.id}>{i.id}</option>)}
        </Select>
      </Field>
      {f.tool_impl && (
        <Field label="Tool definition (JSON: name, description, parameters as JSON Schema)">
          <Textarea rows={10} value={f.tool} onChange={set('tool')} className="font-mono text-xs" spellCheck={false} />
        </Field>
      )}
      {jsonErr && <p className="text-xs text-rose-600">{jsonErr}</p>}
      {skill && <Field label="Change note"><Input value={f.change_note} onChange={set('change_note')} placeholder="What changed?" /></Field>}
      <ErrorText error={save.error} />
      <div className="flex justify-end"><Button type="submit" variant="primary" loading={save.isPending}>{skill ? 'Save as new version' : 'Create skill'}</Button></div>
    </form>
  )
}
