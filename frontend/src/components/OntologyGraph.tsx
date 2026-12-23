import { useQuery } from '@tanstack/react-query'
import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useMemo } from 'react'
import { api, type Decision, type OntologyTrace } from '../api'
import { Spinner, clsx } from './ui'

// How the Super Agent's candidate list was built in ontology mode, drawn left to right:
// subtask -> required capability class (inside its part of the class hierarchy) -> agents that provide a class on
// that branch (qualified) or in the same domain but an unrelated branch (excluded) -> LLM re-rank -> decision.
// Agents whose capabilities all sit in other top-level domains are ruled out by disjointness and grouped in one box.

type Tone = 'subtask' | 'required' | 'path' | 'class' | 'qualified' | 'excluded' | 'llm' | 'picked' | 'created' | 'disjoint'
type BoxData = { title: string; sub?: string; lines?: string[]; tone: Tone; tag?: string }

const TONES: Record<Tone, string> = {
  subtask: 'border-zinc-400 bg-white dark:bg-zinc-900',
  required: 'border-violet-500 bg-violet-50 ring-2 ring-violet-300 dark:bg-violet-500/15 dark:ring-violet-500/40',
  path: 'border-violet-300 bg-white dark:border-violet-500/50 dark:bg-zinc-900',
  class: 'border-zinc-200 bg-white dark:border-zinc-700 dark:bg-zinc-900',
  qualified: 'border-emerald-500 bg-emerald-50 dark:bg-emerald-500/10',
  excluded: 'border-zinc-300 border-dashed bg-zinc-50 opacity-80 dark:border-zinc-600 dark:bg-zinc-800/40',
  llm: 'border-sky-500 bg-sky-50 dark:bg-sky-500/10',
  picked: 'border-emerald-600 bg-emerald-100 ring-2 ring-emerald-300 dark:bg-emerald-500/20 dark:ring-emerald-500/40',
  created: 'border-amber-500 bg-amber-50 ring-2 ring-amber-300 dark:bg-amber-500/15 dark:ring-amber-500/40',
  disjoint: 'border-rose-300 border-dashed bg-rose-50/60 dark:border-rose-500/40 dark:bg-rose-500/5',
}

function Box({ data }: NodeProps<Node<BoxData>>) {
  return (
    <div className={clsx('w-52 rounded-xl border-2 px-3 py-2 text-left shadow-sm', TONES[data.tone])}>
      <Handle type="target" position={Position.Left} className="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
      <Handle type="source" position={Position.Right} className="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
      <Handle id="b" type="source" position={Position.Bottom} className="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
      <Handle id="t" type="target" position={Position.Top} className="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
      {data.tag && <div className="text-[9px] font-semibold uppercase tracking-wide text-zinc-400">{data.tag}</div>}
      <div className="text-xs font-semibold text-zinc-800 dark:text-zinc-100">{data.title}</div>
      {data.sub && <div className="mt-0.5 text-[10px] leading-snug text-zinc-500 dark:text-zinc-400">{data.sub}</div>}
      {data.lines?.map((l, i) => <div key={i} className="mt-0.5 text-[10px] leading-snug text-zinc-600 dark:text-zinc-300">{l}</div>)}
    </div>
  )
}

function Header({ data }: NodeProps<Node<{ title: string; sub?: string }>>) {
  return (
    <div className="w-56 text-left">
      <div className="text-[11px] font-semibold uppercase tracking-wide text-zinc-500">{data.title}</div>
      {data.sub && <div className="text-[10px] text-zinc-400">{data.sub}</div>}
    </div>
  )
}

const nodeTypes = { box: Box, header: Header }
const COL = 250 // tree column width
const ROW = 92 // tree row height
const AGENT_GAP = 128 // min vertical distance between agent boxes

const RELATION: Record<string, string> = { exact: 'provides exactly', narrower: 'a narrower kind of', broader: 'a broader kind that includes' }

function clip(text: string, n: number) {
  if (text.length <= n) return text
  const cut = text.slice(0, n)
  return cut.slice(0, Math.max(cut.lastIndexOf(' '), n - 15)) + '…'
}

function layout(trace: OntologyTrace, d: Decision, subtask?: string) {
  const nodes: Node[] = []
  const edges: Edge[] = []
  const C = trace.classes
  const label = (c: string) => C[c]?.label ?? c
  const domainOf = (c: string) => C[c]?.domain ?? c
  const reqDomains = new Set(trace.required.map(domainOf))
  const ancestorsOf = (c: string) => { const out: string[] = []; let p = C[c]?.parent; while (p) { out.push(p); p = C[p]?.parent } return out }
  const onPath = new Set(trace.required.flatMap((c) => [c, ...ancestorsOf(c)]))
  const via = (v: string) => (v.startsWith('skill:') ? ` (via ${v.slice(6)})` : '')

  // Agents with a capability in a required domain are drawn against the tree; the rest were ruled out by disjointness.
  const inDomainCaps = (caps: Record<string, string>) => Object.keys(caps).filter((c) => reqDomains.has(domainOf(c)))
  const near = trace.agents.filter((a) => a.status === 'qualified' || inDomainCaps(a.caps).length)
  const far = trace.agents.filter((a) => !near.includes(a))

  // Each agent gets edges only from the classes that explain its verdict: the matching class for a qualified agent,
  // its same-domain classes for an excluded one. Other capabilities are listed in its box instead.
  const links = near.map((a) => ({
    a,
    from: a.status === 'qualified' ? [...new Set(a.matches!.map((m) => m.provided))] : inDomainCaps(a.caps),
  }))
  const keep = new Set<string>(onPath)
  for (const { from } of links) for (const c of from) [c, ...ancestorsOf(c)].forEach((x) => keep.add(x))

  // Tree layout, left to right; the branch leading to the required class is drawn first (on top).
  const children: Record<string, string[]> = {}
  const roots: string[] = []
  for (const c of keep) {
    const p = C[c]?.parent
    if (p && keep.has(p)) (children[p] ??= []).push(c)
    else roots.push(c)
  }
  const order = (x: string, y: string) => Number(onPath.has(y)) - Number(onPath.has(x)) || label(x).localeCompare(label(y))
  const pos: Record<string, { x: number; y: number }> = {}
  let row = 0
  let maxDepth = 0
  const walk = (c: string, depth: number) => {
    maxDepth = Math.max(maxDepth, depth)
    const kids = (children[c] ?? []).sort(order)
    if (!kids.length) pos[c] = { x: COL * depth, y: ROW * row++ }
    else {
      kids.forEach((k) => walk(k, depth + 1))
      pos[c] = { x: COL * depth, y: pos[kids[0]].y } // parent level with its first child: straight path to the required class
    }
  }
  roots.sort(order).forEach((r) => walk(r, 0))
  const treeBottom = Math.max(0, row - 1) * ROW

  for (const c of keep) {
    const required = trace.required.includes(c)
    nodes.push({
      id: `c:${c}`, type: 'box', position: pos[c],
      data: { title: label(c), tag: !C[c]?.parent ? 'domain' : required ? 'required class' : 'class', sub: `:${c}`,
        tone: required ? 'required' : onPath.has(c) ? 'path' : 'class' } satisfies BoxData,
    })
    const p = C[c]?.parent
    if (p && keep.has(p)) {
      edges.push({ id: `sub:${c}`, source: `c:${p}`, target: `c:${c}`, type: 'smoothstep',
        style: { stroke: onPath.has(c) ? '#8b5cf6' : '#a1a1aa', strokeWidth: onPath.has(c) ? 2.5 : 1.25 } })
    }
  }

  // Subtask above the required class, with a straight arrow down into it.
  const req0 = trace.required[0]
  const subY = -190
  nodes.push({
    id: 'subtask', type: 'box', position: { x: pos[req0]?.x ?? 0, y: subY },
    data: { tag: `subtask ${d.subtask_id} · step 1: classify`, title: clip(subtask ?? d.subtask_id, 110),
      sub: `the Super Agent tagged it: needs ${trace.required.map(label).join(', ')}`, tone: 'subtask' } satisfies BoxData,
  })
  for (const c of trace.required) {
    edges.push({ id: `need:${c}`, source: 'subtask', sourceHandle: 'b', target: `c:${c}`, targetHandle: 't', label: 'needs',
      animated: true, style: { stroke: '#8b5cf6', strokeWidth: 2 }, markerEnd: { type: MarkerType.ArrowClosed, color: '#8b5cf6' },
      labelStyle: { fontSize: 11, fill: '#7c3aed', fontWeight: 600 }, labelBgStyle: { fill: 'transparent' } })
  }

  // Agents column: each box as close as possible to the class it hangs from, never overlapping.
  const agentX = COL * (maxDepth + 1) + 90
  const anchor = (from: string[]) => Math.min(...from.filter((c) => pos[c]).map((c) => pos[c].y), 1e9)
  links.sort((x, y) => anchor(x.from) - anchor(y.from) || Number(y.a.status === 'qualified') - Number(x.a.status === 'qualified'))
  let lastY = -1e9
  const agentY: Record<string, number> = {}
  for (const { a, from } of links) {
    const y = Math.max(anchor(from) === 1e9 ? 0 : anchor(from), lastY + AGENT_GAP)
    agentY[a.agent_id] = lastY = y
    const q = a.status === 'qualified'
    const shown = new Set(from)
    const others = Object.entries(a.caps).filter(([c]) => !shown.has(c)).map(([c, v]) => `${label(c)}${via(v)}`)
    nodes.push({
      id: `a:${a.agent_id}`, type: 'box', position: { x: agentX, y },
      data: {
        tag: q ? '✓ qualified' : '✗ ruled out', title: a.name, tone: q ? 'qualified' : 'excluded',
        lines: q
          ? [...a.matches!.map((m) => m.relation === 'exact' ? `provides ${label(m.required)}` : `provides ${label(m.provided)}: ${RELATION[m.relation]} ${label(m.required)}`),
            ...(others.length ? [`also: ${others.join(', ')}`] : [])]
          : [`provides ${from.map((c) => label(c) + via(a.caps[c])).join(', ')}`,
            `different branch: not a kind of ${trace.required.map(label).join(', ')}`],
      } satisfies BoxData,
    })
    for (const c of from) {
      if (!pos[c]) continue
      const m = a.matches?.find((x) => x.provided === c)
      edges.push({
        id: `p:${a.agent_id}:${c}`, source: `c:${c}`, target: `a:${a.agent_id}`,
        label: m ? `${m.relation}${via(m.via)}` : via(a.caps[c]).trim() || undefined,
        style: { stroke: m ? '#10b981' : '#a1a1aa', strokeWidth: m ? 2 : 1.25, strokeDasharray: m ? undefined : '5 4' },
        labelStyle: { fontSize: 10, fill: m ? '#059669' : '#71717a', fontWeight: m ? 600 : 400 },
        labelBgStyle: { fill: 'var(--xy-background-color, #fff)' }, labelBgPadding: [4, 2],
      })
    }
  }
  const agentsBottom = Math.max(lastY, 0)

  // Agents ruled out by disjointness, in one box under the tree.
  if (far.length) {
    const byDomain: Record<string, string[]> = {}
    for (const a of far) {
      const key = [...new Set(Object.keys(a.caps).map((c) => label(domainOf(c))))].join(' + ') || 'no capabilities'
      ;(byDomain[key] ??= []).push(a.name)
    }
    const firstDomain = [...reqDomains][0]
    nodes.push({
      id: 'disjoint', type: 'box', position: { x: pos[firstDomain]?.x ?? 0, y: treeBottom + 170 },
      data: {
        tag: `✗ ruled out by disjointness (${far.length})`, tone: 'disjoint',
        title: `Only work outside ${[...reqDomains].map(label).join(', ')}`,
        sub: 'Top-level domains are owl:AllDisjointClasses: nothing in them can be a kind of the required class.',
        lines: Object.entries(byDomain).map(([dom, names]) => `${dom}: ${names.join(', ')}`),
      } satisfies BoxData,
    })
    if (pos[firstDomain]) {
      edges.push({ id: 'disj', source: `c:${firstDomain}`, sourceHandle: 'b', target: 'disjoint', targetHandle: 't', label: 'owl:disjointWith',
        style: { stroke: '#f43f5e', strokeDasharray: '6 4', strokeWidth: 1.5 }, labelStyle: { fontSize: 10, fill: '#e11d48' } })
    }
  }

  // LLM re-rank and the decision, level with the qualified agents.
  const qualifiedIds = links.filter((l) => l.a.status === 'qualified').map((l) => l.a.agent_id)
  const qys = qualifiedIds.map((id) => agentY[id])
  const midY = qys.length ? (Math.min(...qys) + Math.max(...qys)) / 2 : Math.max(0, agentsBottom / 2)
  const llmX = agentX + COL + 60
  nodes.push({
    id: 'llm', type: 'box', position: { x: llmX, y: midY },
    data: {
      tag: 'step 4: LLM re-rank', tone: 'llm',
      title: qualifiedIds.length ? `${qualifiedIds.length} candidate${qualifiedIds.length > 1 ? 's' : ''} scored 0–1` : 'Nobody qualified',
      sub: qualifiedIds.length ? `reuse if score ≥ ${d.threshold.toFixed(2)}` : 'skipped: no agent provides this kind of work',
      lines: d.candidates.map((c) => `${c.name}: ${c.score.toFixed(2)}${c.score >= d.threshold ? ' ✓' : ''}`),
    } satisfies BoxData,
  })
  for (const id of qualifiedIds) {
    edges.push({ id: `l:${id}`, source: `a:${id}`, target: 'llm', style: { stroke: '#10b981', strokeWidth: 2 },
      markerEnd: { type: MarkerType.ArrowClosed, color: '#10b981' } })
  }
  const reuse = d.action === 'reuse'
  nodes.push({
    id: 'decision', type: 'box', position: { x: llmX + COL + 20, y: midY },
    data: { tag: `step 5: ${reuse ? 'reuse' : 'create'}`, title: d.agent_name, tone: reuse ? 'picked' : 'created',
      sub: reuse ? `score ${d.score?.toFixed(2)} ≥ ${d.threshold.toFixed(2)}`
        : d.design?.capability_classes?.length ? `new agent; provides ${d.design.capability_classes.join(', ')}` : 'new agent designed' } satisfies BoxData,
  })
  edges.push({ id: 'dec', source: 'llm', target: 'decision', style: { stroke: reuse ? '#059669' : '#d97706', strokeWidth: 2 },
    markerEnd: { type: MarkerType.ArrowClosed, color: reuse ? '#059669' : '#d97706' } })

  // Column headings.
  const headY = subY - 70
  const heads: [string, number, string, string][] = [
    ['h-tree', 0, 'Step 2: ontology reasoning', 'class hierarchy; lines are subClassOf'],
    ['h-agents', agentX, 'Step 3: shortlist', 'every agent with work in this domain'],
    ['h-llm', llmX, 'Step 4: re-rank', 'the LLM only sees the shortlist'],
    ['h-dec', llmX + COL + 20, 'Step 5: decision', ''],
  ]
  for (const [id, x, title, sub] of heads) nodes.push({ id, type: 'header', position: { x, y: headY }, data: { title, sub }, draggable: false })
  return { nodes, edges }
}

export function OntologyGraph({ d, subtask }: { d: Decision; subtask?: string }) {
  const stored = d.ontology?.trace
  const live = useQuery({
    queryKey: ['ontology-explain', d.ontology?.required],
    queryFn: () => api.ontologyExplain(d.ontology!.required),
    enabled: !stored && !!d.ontology?.required?.length,
  })
  const trace = stored ?? live.data
  const graph = useMemo(() => (trace ? layout(trace, d, subtask) : null), [trace, d, subtask])

  if (!d.ontology) return null
  if (d.ontology.fallback) return <p className="p-4 text-sm text-amber-700">The ontology wasn't used for this decision: {d.ontology.fallback}</p>
  if (!graph) return <div className="flex justify-center p-10"><Spinner /></div>
  return (
    <div className="space-y-2">
      <ol className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-zinc-600 dark:text-zinc-400">
        <li><b className="text-violet-600">1 Classify</b> the Super Agent tagged the subtask with a capability class</li>
        <li><b className="text-violet-600">2 Reason</b> HermiT: subclass hierarchy, property chain (skills), closure, disjointness</li>
        <li><b className="text-emerald-600">3 Shortlist</b> agents providing that class, a narrower or a broader one</li>
        <li><b className="text-sky-600">4 Re-rank</b> the LLM scores only the shortlist</li>
        <li><b className="text-emerald-700">5 Decide</b> reuse or create</li>
      </ol>
      {!stored && <p className="text-[11px] text-amber-600">This task ran before reasoning traces were saved, so the graph is rebuilt from the agents as they are now.</p>}
      <div className="h-[620px] rounded-xl border border-zinc-200 dark:border-zinc-800">
        <ReactFlow nodes={graph.nodes} edges={graph.edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: 0.08 }} minZoom={0.2} proOptions={{ hideAttribution: true }}
          nodesConnectable={false} elementsSelectable={false}>
          <Background gap={16} />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <p className="text-[11px] text-zinc-500">Purple line: the subClassOf path from the domain down to the required class. Green: the capability that qualifies an agent (exact, narrower or broader). Grey dashed: a capability in the same domain but on another branch. "via run_python": inferred from a skill through the property chain.</p>
    </div>
  )
}
