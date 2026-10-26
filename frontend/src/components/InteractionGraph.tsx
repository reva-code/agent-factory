import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { Sparkles } from 'lucide-react'
import { useMemo } from 'react'
import type { Task, TaskEvent } from '../api'
import { displayName, type Names } from './Timeline'
import { agentColor, clsx } from './ui'

type AgentNodeData = { id: string; label: string; sub: string; running: boolean; created: boolean; done: number }

function AgentNode({ data }: NodeProps<Node<AgentNodeData>>) {
  const c = agentColor(data.id)
  return (
    <div className={clsx('w-44 rounded-xl border-2 bg-white px-3 py-2 shadow-sm dark:bg-zinc-900', data.running ? 'pulse-ring' : '')}
      style={{ borderColor: c.hex }}>
      {SIDES.map(([side, pos]) => (
        <span key={side}>
          <Handle id={`s-${side}`} type="source" position={pos} className="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
          <Handle id={`t-${side}`} type="target" position={pos} className="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
        </span>
      ))}
      <div className="flex items-center gap-1.5">
        <span className={clsx('size-2.5 shrink-0 rounded-full', c.dot)} />
        <span className="truncate text-xs font-semibold text-zinc-800 dark:text-zinc-100">{data.label}</span>
        {data.created && <Sparkles className="size-3 shrink-0 text-amber-500" aria-label="created for this task" />}
      </div>
      <div className="mt-0.5 truncate text-[10px] text-zinc-500">{data.sub}</div>
    </div>
  )
}

const SIDES = [['top', Position.Top], ['bottom', Position.Bottom], ['left', Position.Left], ['right', Position.Right]] as const
const nodeTypes = { agent: AgentNode }

export function InteractionGraph({ task, events, names }: { task: Task; events: TaskEvent[]; names: Names }) {
  const { nodes, edges } = useMemo(() => {
    const messages = events.filter((e) => e.type === 'message').map((e) => e.data)
    const created = new Set(task.decisions.filter((d) => d.action === 'create').map((d) => d.agent_id))
    const planAgents = [...new Set((task.plan?.steps ?? []).map((s) => s.agent_id))]
    const nested = [...new Set(task.steps.filter((s) => s.depth > 0).map((s) => s.agent_id))].filter((a) => !planAgents.includes(a))
    const extra = [...new Set(messages.flatMap((m) => [m.from_agent, m.to_agent]).filter(Boolean) as string[])]
      .filter((a) => !['user', 'super_agent'].includes(a) && !planAgents.includes(a) && !nested.includes(a))

    const status = (id: string) => {
      const steps = task.steps.filter((s) => s.agent_id === id)
      const running = steps.some((s) => s.status === 'running')
      const done = steps.filter((s) => s.status === 'completed').length
      const failed = steps.some((s) => s.status === 'failed')
      return { running, done, sub: running ? 'working…' : failed ? 'failed' : steps.length ? `${done}/${steps.length} step(s) done` : 'idle' }
    }

    const W = 210
    const row = (ids: string[], y: number) => ids.map((id, i) => ({ id, x: (i - (ids.length - 1) / 2) * W, y }))
    const placed = [
      { id: 'user', x: -W * 1.2, y: 0 },
      { id: 'super_agent', x: W * 0.2, y: 0 },
      ...row(planAgents, 170),
      ...row([...nested, ...extra], 340),
    ]
    const nodes: Node<AgentNodeData>[] = placed.map(({ id, x, y }) => {
      const st = id === 'user' || id === 'super_agent'
        ? { running: id === 'super_agent' && ['analyzing', 'matching', 'planning'].includes(task.status), done: 0,
            sub: id === 'user' ? 'requester' : task.status.replace('_', ' ') }
        : status(id)
      return {
        id, type: 'agent', position: { x, y },
        data: { id, label: displayName(names, id), sub: st.sub, running: st.running, created: created.has(id), done: st.done },
      }
    })

    // One edge per unordered pair; arrows on the directions that were used.
    const pairs = new Map<string, { a: string; b: string; ab: number; ba: number; last: number; types: Set<string> }>()
    messages.forEach((m, i) => {
      if (!m.to_agent) return
      const [a, b] = [m.from_agent, m.to_agent].sort()
      const key = `${a}|${b}`
      const p = pairs.get(key) ?? { a, b, ab: 0, ba: 0, last: 0, types: new Set<string>() }
      if (m.from_agent === a) p.ab++
      else p.ba++
      p.last = i
      p.types.add(m.type)
      pairs.set(key, p)
    })
    const recent = messages.length - 3
    const live = !['completed', 'failed', 'rejected', 'cancelled'].includes(task.status)
    const pos = Object.fromEntries(placed.map((n) => [n.id, n]))
    const edges: Edge[] = [...pairs.values()].filter((p) => pos[p.a] && pos[p.b]).map((p) => {
      const handoff = p.types.has('handoff')
      const color = handoff ? '#8b5cf6' : '#a1a1aa'
      const marker = { type: MarkerType.ArrowClosed, color, width: 16, height: 16 }
      // Route from the upper (or left) node to the lower (or right) one; arrows show which directions were used.
      const [pa, pb] = [pos[p.a], pos[p.b]]
      const vertical = Math.abs(pa.y - pb.y) > 40
      const aFirst = vertical ? pa.y < pb.y : pa.x < pb.x
      const [src, dst] = aFirst ? [p.a, p.b] : [p.b, p.a]
      const fwd = aFirst ? p.ab : p.ba // messages src -> dst
      const back = aFirst ? p.ba : p.ab
      return {
        id: `${p.a}-${p.b}`,
        source: src,
        target: dst,
        sourceHandle: vertical ? 's-bottom' : 's-right',
        targetHandle: vertical ? 't-top' : 't-left',
        label: `${p.ab + p.ba}`,
        animated: live && p.last >= recent,
        style: { stroke: color, strokeWidth: 1.5 + Math.min(3, (p.ab + p.ba) / 3) },
        markerEnd: fwd ? marker : undefined,
        markerStart: back ? marker : undefined,
        labelStyle: { fontSize: 10 },
        labelBgPadding: [4, 2] as [number, number],
        labelBgBorderRadius: 4,
      }
    })
    return { nodes, edges }
  }, [task, events, names])

  return (
    <div className="h-[calc(100vh-260px)] min-h-[420px]">
      <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: 0.25, maxZoom: 1 }}
        nodesConnectable={false} proOptions={{ hideAttribution: true }} minZoom={0.3}>
        <Background gap={20} size={1} className="!bg-transparent" />
        <Controls showInteractive={false} />
      </ReactFlow>
      <div className="flex flex-wrap gap-4 border-t border-zinc-100 px-4 py-2 text-[11px] text-zinc-500 dark:border-zinc-800">
        <span className="flex items-center gap-1"><Sparkles className="size-3 text-amber-500" /> created for this task</span>
        <span className="flex items-center gap-1"><span className="inline-block h-0.5 w-4 bg-violet-500" /> handoff / delegation</span>
        <span>Edge label / thickness = messages exchanged</span>
      </div>
    </div>
  )
}
