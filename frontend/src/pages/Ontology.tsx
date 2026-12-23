import { useQuery } from '@tanstack/react-query'
import { CheckCircle2, ChevronDown, ChevronRight, Download, Network, XCircle } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, type OntologyAgent, type OntologyClass } from '../api'
import { Badge, Card, Empty, ErrorText, Spinner, agentColor, clsx } from '../components/ui'

const RELATION: Record<string, string> = {
  exact: 'provides exactly this',
  narrower: 'provides a narrower kind',
  broader: 'provides a broader kind that includes this',
}

export default function OntologyPage() {
  const q = useQuery({ queryKey: ['ontology'], queryFn: api.ontology })
  const [params, setParams] = useSearchParams()
  const selected = params.get('class')
  const focusAgent = params.get('agent')

  const tree = useMemo(() => {
    const children: Record<string, OntologyClass[]> = {}
    for (const c of q.data?.classes ?? []) for (const p of c.parents.length ? c.parents : ['Capability']) (children[p] ??= []).push(c)
    for (const k in children) children[k].sort((a, b) => a.label.localeCompare(b.label))
    return children
  }, [q.data])

  // capability -> agents that assert it or get it from a skill
  const providers = useMemo(() => {
    const out: Record<string, { agent: OntologyAgent; via: string }[]> = {}
    for (const a of q.data?.agents ?? []) for (const [c, via] of Object.entries(a.direct)) (out[c] ??= []).push({ agent: a, via })
    return out
  }, [q.data])

  if (q.isLoading) return <div className="flex justify-center p-10"><Spinner /></div>
  if (q.error) return <ErrorText error={q.error} />
  const o = q.data!
  const byName = Object.fromEntries(o.classes.map((c) => [c.name, c]))
  const select = (name: string | null) => setParams(name ? { class: name } : {})

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Ontology</h1>
          <p className="max-w-3xl text-sm text-zinc-500">
            The capability ontology (OWL 2) the Super Agent uses when matching by ontology: kinds of work, which agents provide them, and
            what a reasoner infers from that. Edit <span className="font-mono text-xs">backend/app/ontology/agent_factory.ttl</span> in
            Protégé, or export the full ontology with the agents below.
          </p>
        </div>
        <div className="flex gap-2">
          <a href="/api/ontology/export?format=turtle" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-sm font-medium hover:bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-900 dark:hover:bg-zinc-800"><Download className="size-4" /> Turtle</a>
          <a href="/api/ontology/export?format=rdfxml" className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-sm font-medium hover:bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-900 dark:hover:bg-zinc-800"><Download className="size-4" /> RDF/XML (.owl)</a>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-zinc-200 bg-white px-4 py-2.5 text-sm dark:border-zinc-800 dark:bg-zinc-900">
        {o.consistent === true && <span className="flex items-center gap-1.5 text-emerald-700 dark:text-emerald-400"><CheckCircle2 className="size-4" /> Consistent</span>}
        {o.consistent === false && <span className="flex items-center gap-1.5 text-rose-700 dark:text-rose-400"><XCircle className="size-4" /> Inconsistent</span>}
        {o.reasoner && <span className="text-zinc-500">{o.reasoner === 'pellet' ? 'Pellet' : 'HermiT'} · {o.reasoner_ms} ms</span>}
        <span className="text-zinc-500">{o.classes.length} capability classes · {o.agents.length} agents · {Object.keys(o.defined).length} defined classes</span>
        {o.error && <span className="text-rose-600">{o.error}</span>}
      </div>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <Card title="Capability classes">
          <div className="max-h-[70vh] overflow-y-auto p-2 text-sm">
            <Tree name="Capability" tree={tree} providers={providers} selected={selected} onSelect={select} depth={0} />
          </div>
        </Card>
        <div className="space-y-4">
          {selected && byName[selected] ? <ClassDetail c={byName[selected]} byName={byName} onSelect={select} />
            : <Card title="Who can do this?"><div className="p-4 text-sm text-zinc-500">Pick a class to see its definition and the agents the reasoner shortlists for it: the same list the Super Agent re-ranks.</div></Card>}
          <Card title="Agents, as the reasoner sees them">
            <div className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {!o.agents.length && <Empty icon={<Network />} title="No agents" />}
              {o.agents.map((a) => (
                <div key={a.agent_id} className={clsx('space-y-1.5 p-3 text-sm', focusAgent === a.agent_id && 'bg-indigo-50/60 dark:bg-indigo-500/10')}>
                  <Link to={`/agents/${a.agent_id}`} className={clsx('font-medium hover:underline', agentColor(a.agent_id).text)}>{a.name}</Link>
                  <div className="flex flex-wrap items-center gap-1 text-xs">
                    <span className="text-zinc-500">provides</span>
                    {Object.entries(a.direct).map(([c, via]) => (
                      <button key={c} onClick={() => select(c)} title={via === 'asserted' ? 'asserted on the agent' : `inferred from skill ${via.slice(6)} (hasSkill o enables -> provides)`}>
                        <Badge color={via === 'asserted' ? 'indigo' : 'sky'}>{c}{via !== 'asserted' && ` · ${via.slice(6)}`}</Badge>
                      </button>
                    ))}
                    {!Object.keys(a.direct).length && <span className="text-zinc-400">nothing</span>}
                  </div>
                  {!!a.types.length && (
                    <div className="flex flex-wrap items-center gap-1 text-xs">
                      <span className="text-zinc-500">classified as</span>
                      {a.types.map((t) => <Badge key={t} color="violet">{o.defined[t] ?? t}</Badge>)}
                    </div>
                  )}
                  {!!a.unknown.length && <div className="text-xs text-amber-600">Not in the ontology: {a.unknown.join(', ')}</div>}
                </div>
              ))}
            </div>
            <div className="border-t border-zinc-100 px-3 py-2 text-[11px] text-zinc-500 dark:border-zinc-800">
              <Badge color="indigo">asserted</Badge> given to the agent · <Badge color="sky">via skill</Badge> inferred through the property chain ·{' '}
              <Badge color="violet">classified</Badge> defined classes (Translator, ToolUsingAgent, FoodSpecialist, ...) the reasoner put it in
            </div>
          </Card>
        </div>
      </div>
    </div>
  )
}

function Tree({ name, tree, providers, selected, onSelect, depth }: {
  name: string; tree: Record<string, OntologyClass[]>; providers: Record<string, { agent: OntologyAgent; via: string }[]>
  selected: string | null; onSelect: (n: string) => void; depth: number
}) {
  return (
    <ul className={clsx(depth > 0 && 'ml-4 border-l border-zinc-100 pl-2 dark:border-zinc-800')}>
      {(tree[name] ?? []).map((c) => <TreeNode key={c.name} c={c} tree={tree} providers={providers} selected={selected} onSelect={onSelect} depth={depth} />)}
    </ul>
  )
}

function TreeNode({ c, tree, providers, selected, onSelect, depth }: {
  c: OntologyClass; tree: Record<string, OntologyClass[]>; providers: Record<string, { agent: OntologyAgent; via: string }[]>
  selected: string | null; onSelect: (n: string) => void; depth: number
}) {
  const [open, setOpen] = useState(depth < 1)
  const kids = tree[c.name] ?? []
  const who = providers[c.name] ?? []
  return (
    <li>
      <div className={clsx('flex items-center gap-1 rounded-md px-1 py-0.5', selected === c.name && 'bg-indigo-50 dark:bg-indigo-500/15')}>
        {kids.length ? (
          <button onClick={() => setOpen(!open)} className="text-zinc-400 hover:text-zinc-700">{open ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}</button>
        ) : <span className="w-3.5" />}
        <button onClick={() => onSelect(c.name)} className="truncate text-left hover:underline" title={c.comment}>{c.label}</button>
        {c.learned && <Badge color="amber">learned</Badge>}
        <span className="ml-auto flex shrink-0 gap-0.5">
          {who.map(({ agent, via }) => (
            <span key={agent.agent_id} title={`${agent.name}${via === 'asserted' ? '' : ` (via ${via.slice(6)})`}`}
              className={clsx('size-2 rounded-full', agentColor(agent.agent_id).dot, via !== 'asserted' && 'opacity-40')} />
          ))}
        </span>
      </div>
      {open && kids.length > 0 && <Tree name={c.name} tree={tree} providers={providers} selected={selected} onSelect={onSelect} depth={depth + 1} />}
    </li>
  )
}

function ClassDetail({ c, byName, onSelect }: { c: OntologyClass; byName: Record<string, OntologyClass>; onSelect: (n: string) => void }) {
  const q = useQuery({ queryKey: ['ontology-query', c.name], queryFn: () => api.ontologyQuery([c.name]) })
  const path = [...(c.ancestors ?? [])].sort((a, b) => (byName[a]?.ancestors?.length ?? 0) - (byName[b]?.ancestors?.length ?? 0))
  return (
    <Card title={<span>{c.label} <span className="font-mono text-xs font-normal text-zinc-400">:{c.name}</span></span>}>
      <div className="space-y-3 p-4 text-sm">
        {c.comment && <p className="text-zinc-600 dark:text-zinc-400">{c.comment}</p>}
        <div className="flex flex-wrap items-center gap-1 text-xs">
          <span className="text-zinc-500">subClassOf</span>
          {path.length ? path.map((a) => <button key={a} onClick={() => onSelect(a)}><Badge>{byName[a]?.label ?? a}</Badge></button>)
            : <Badge>Capability</Badge>}
        </div>
        <div>
          <div className="mb-1 text-xs font-medium text-zinc-500">Agents the reasoner shortlists</div>
          {q.isLoading && <Spinner />}
          {q.data && !q.data.qualified.length && <p className="text-xs text-zinc-500">None. A subtask needing this gets a newly designed agent.</p>}
          <ul className="space-y-1">
            {q.data?.qualified.map((a) => (
              <li key={a.agent_id} className="flex flex-wrap items-center gap-1.5 text-xs">
                <Link to={`/agents/${a.agent_id}`} className={clsx('font-medium hover:underline', agentColor(a.agent_id).text)}>{a.name}</Link>
                {a.matches.map((m) => (
                  <span key={m.required} className="text-zinc-500">
                    {RELATION[m.relation]}{m.relation !== 'exact' && <> (<button className="underline" onClick={() => onSelect(m.provided)}>{byName[m.provided]?.label ?? m.provided}</button>)</>}
                    {m.via.startsWith('skill:') && <> via skill {m.via.slice(6)}</>}
                  </span>
                ))}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </Card>
  )
}
