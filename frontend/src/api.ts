// Typed client for the Agent Factory API (mirrors backend/app/schemas.py).

export type ToolDef = { name: string; description: string; parameters: Record<string, unknown> }

export type Skill = {
  id: string
  version: number
  latest_version: number
  name: string
  description: string
  tags: string[]
  instructions: string
  tool: ToolDef | null
  tool_impl: string | null
  input_schema: Record<string, unknown> | null
  output_schema: Record<string, unknown> | null
  change_note: string
  used_by: number
  created_at: string
  updated_at: string
}

export type SkillIn = {
  id?: string | null
  name: string
  description: string
  tags: string[]
  instructions: string
  tool: ToolDef | null
  tool_impl: string | null
  input_schema?: Record<string, unknown> | null
  output_schema?: Record<string, unknown> | null
  change_note?: string
}

export type ToolImpl = { id: string; default_tool: ToolDef | null; doc: string }

export type AgentSkill = { skill_id: string; version: number; name: string; latest_version: number }

export type Agent = {
  id: string
  version: number
  latest_version: number
  name: string
  role: string
  system_prompt: string
  model: string | null
  temperature: number | null
  skills: AgentSkill[]
  tags: string[]
  capability_classes: string[]
  created_by: 'user' | 'super_agent'
  parent_id: string | null
  usage_count: number
  success_count: number
  failure_count: number
  success_rate: number | null
  change_note: string
  runtime: 'local' | 'ax'
  runtime_config: { cpu?: string; memory?: string } | null
  created_at: string
  updated_at: string
}

export type AgentIn = {
  name: string
  role: string
  system_prompt: string
  model: string | null
  temperature: number | null
  skills: { skill_id: string; version?: number | null }[]
  tags: string[]
  capability_classes?: string[]
  change_note?: string
  runtime?: 'local' | 'ax'
  runtime_config?: { cpu?: string; memory?: string } | null
}

export type AgentVersion = {
  version: number
  name: string
  role: string
  model: string | null
  skills: { skill_id: string; version: number }[]
  change_note: string
  created_at: string
}

export type Settings = {
  default_model: string
  orchestrator_model: string
  available_models: string[]
  reasoning_effort: string
  match_threshold: number
  match_strategy: 'embedding' | 'ontology'
  max_turns: number
  max_depth: number
  max_cost_usd: number
  max_tokens: number
  task_timeout_s: number
  max_parallel: number
  max_retries: number
  require_approval_default: boolean
  guards: Record<string, GuardConfig>
  blocked_terms: string[]
  guard_model: string
  ax: AXSettings
}

export type AXSettings = {
  enabled: boolean
  context: string
  atespace: string
  ax_bin: string
  ate_bin: string
  image: string
  repo: string
  secrets_dir: string
  push_default: boolean
  ai_review: boolean
  suspend_while_waiting: boolean
  keep_finished: boolean
  run_all_agents: boolean
  runtime_image: string
  kubectl_bin: string
  router_port: number
  idle_suspend_seconds: number
  actor_cpu: string
  actor_memory: string
}

export type AXStatus = {
  enabled: boolean
  cluster: { ok: boolean; workers?: number; error?: string }
  secrets: Record<string, string>
  repo: string
}

export type AXStep = {
  name: string
  branch: string
  push: boolean
  phase: string
  actor: string | null
  node: string | null
  pod: string | null
  nodes: string[]
  diffstat: string | null
  verdict: string | null
  decision: 'push' | 'nopush' | 'reject' | null
  pushed: { sha: string; branch: string } | null
  result: string | null
  error: string | null
  diff: string[]
}

export type GuardConfig = { enabled: boolean; action: 'block' | 'warn'; stages: ('input' | 'output')[] }
export type GuardInfo = { id: string; name: string; description: string; kind: 'llm' | 'rule'; config: GuardConfig | null }
export type GuardResult = { guard_id: string; name: string; verdict: 'pass' | 'warn' | 'block' | 'error'; reason: string; details: Record<string, unknown> }

export type TaskStatus =
  | 'pending' | 'analyzing' | 'matching' | 'awaiting_approval' | 'planning' | 'running'
  | 'completed' | 'failed' | 'rejected' | 'cancelled' | 'blocked'

export const TERMINAL: TaskStatus[] = ['completed', 'failed', 'rejected', 'cancelled', 'blocked']

export type TaskSummary = {
  id: string
  requirement: string
  status: TaskStatus
  tokens_in: number
  tokens_out: number
  cost_usd: number
  rerun_of: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  agent_ids: string[]
}

export type Candidate = { agent_id: string; name: string; similarity: number; score: number; reasoning: string }

export type Decision = {
  subtask_id: string
  action: 'reuse' | 'create'
  agent_id: string
  agent_name: string
  score: number | null
  threshold: number
  reasoning: string
  candidates: Candidate[]
  design: { name: string; role: string; system_prompt: string; skills: string[]; tags: string[]; model: string | null; capability_classes?: string[] } | null
  ontology?: OntologyDecision | null
}

export type OntologyMatch = { required: string; provided: string; relation: 'exact' | 'narrower' | 'broader'; via: string }
export type OntologyDecision = {
  required: string[]
  unknown?: string[]
  reasoner?: string
  reasoner_ms?: number
  fallback?: string | null
  qualified?: { agent_id: string; name: string; matches: OntologyMatch[] }[]
  trace?: OntologyTrace
}

export type OntologyTrace = {
  required: string[]
  classes: Record<string, { label: string; parent: string | null; domain: string }>
  agents: {
    agent_id: string; name: string; caps: Record<string, string>; status: 'qualified' | 'excluded'
    matches?: OntologyMatch[]; reason?: string; types: string[]
  }[]
  disjoint_domains: string[]
}

export type OntologyClass = { name: string; label: string; comment: string; parents: string[]; ancestors?: string[]; learned?: boolean }
export type OntologyAgent = { agent_id: string; name: string; direct: Record<string, string>; provides: string[]; types: string[]; unknown: string[] }
export type OntologyInfo = {
  classes: OntologyClass[]
  agents: OntologyAgent[]
  defined: Record<string, string>
  consistent: boolean | null
  error: string | null
  reasoner: string | null
  reasoner_ms: number | null
}

export type Subtask = { id: string; description: string; capabilities: string[]; depends_on: string[]; capability_classes?: string[] }
export type Analysis = { summary: string; mode: 'single' | 'multi'; capabilities: string[]; subtasks: Subtask[]; reasoning: string }

export type PlanStep = {
  id: string
  subtask_id: string
  agent_id: string
  agent_name: string
  action: 'reuse' | 'create'
  instruction: string
  depends_on: string[]
}
export type Plan = { strategy: string; hierarchical: boolean; steps: PlanStep[]; reasoning: string }

export type TaskStep = {
  step_id: string
  agent_id: string
  agent_version: number
  instruction: string
  depends_on: string[]
  parent_step_id: string | null
  depth: number
  status: string
  ax: AXStep | null
  output: string | null
  error: string | null
  tokens_in: number
  tokens_out: number
  cost_usd: number
  started_at: string | null
  finished_at: string | null
}

export type Message = {
  id: string
  seq: number
  task_id?: string
  from_agent: string
  to_agent: string | null
  type: 'request' | 'response' | 'info' | 'handoff'
  content: string
  meta: Record<string, unknown>
  timestamp: string
}

export type Task = TaskSummary & {
  require_approval: boolean
  options: { ax_push?: boolean } | null
  approval: { kind: string; payload: { plan: Plan; new_agents: (Decision['design'] & { agent_id: string })[] } } | null
  analysis: Analysis | null
  plan: Plan | null
  decisions: Decision[]
  output: string | null
  error: string | null
  steps: TaskStep[]
  messages: Message[]
  agents: Record<string, { name: string; created_by: string; version: number; deleted: boolean }>
}

export type TaskEvent = { id: number; task_id: string; type: string; data: Record<string, any>; timestamp: string }

export type ModelsInfo = {
  models: string[]
  default_model: string
  orchestrator_model: string
  providers: Record<string, boolean>
  embedder: string
  litellm_proxy: { enabled: boolean; url: string | null; last_sync: string | null; last_error: string | null; skills_published?: number; plugins_published?: number; agent_keys?: number }
}

export type TaskFile = { path: string; size: number }

class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: body !== undefined ? { 'content-type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!r.ok) {
    let detail = r.statusText
    try {
      const j = await r.json()
      detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch { /* not json */ }
    throw new ApiError(r.status, detail)
  }
  return r.status === 204 ? (undefined as T) : r.json()
}

const qs = (p: Record<string, string | undefined>) => {
  const s = new URLSearchParams(Object.entries(p).filter(([, v]) => v) as [string, string][]).toString()
  return s ? `?${s}` : ''
}

export const api = {
  skills: (q?: string) => req<Skill[]>('GET', `/api/skills${qs({ q })}`),
  skill: (id: string) => req<Skill>('GET', `/api/skills/${id}`),
  skillVersions: (id: string) => req<Skill[]>('GET', `/api/skills/${id}/versions`),
  skillAgents: (id: string) => req<{ agent_id: string; name: string; skill_version: number }[]>('GET', `/api/skills/${id}/agents`),
  createSkill: (b: SkillIn) => req<Skill>('POST', '/api/skills', b),
  updateSkill: (id: string, b: SkillIn) => req<Skill>('PUT', `/api/skills/${id}`, b),
  deleteSkill: (id: string) => req<void>('DELETE', `/api/skills/${id}`),
  toolImpls: () => req<ToolImpl[]>('GET', '/api/tool-impls'),

  agents: (p: { q?: string; created_by?: string } = {}) => req<Agent[]>('GET', `/api/agents${qs(p)}`),
  agent: (id: string, version?: number) => req<Agent>('GET', `/api/agents/${id}${qs({ version: version?.toString() })}`),
  agentVersions: (id: string) => req<AgentVersion[]>('GET', `/api/agents/${id}/versions`),
  createAgent: (b: AgentIn) => req<Agent>('POST', '/api/agents', b),
  updateAgent: (id: string, b: AgentIn) => req<Agent>('PUT', `/api/agents/${id}`, b),
  deleteAgent: (id: string) => req<void>('DELETE', `/api/agents/${id}`),
  cloneAgent: (id: string, name?: string) => req<Agent>('POST', `/api/agents/${id}/clone`, { name }),
  runAgent: (id: string, requirement: string, ax_push?: boolean) =>
    req<TaskSummary>('POST', `/api/agents/${id}/run`, { requirement, ax_push }),

  tasks: (p: { status?: string; q?: string } = {}) => req<TaskSummary[]>('GET', `/api/tasks${qs(p)}`),
  task: (id: string) => req<Task>('GET', `/api/tasks/${id}`),
  createTask: (requirement: string, require_approval: boolean, ax_push?: boolean) =>
    req<TaskSummary>('POST', '/api/tasks', { requirement, require_approval, ax_push }),
  reviewStep: (taskId: string, stepId: string, decision: 'push' | 'nopush' | 'reject') =>
    req<void>('POST', `/api/tasks/${taskId}/steps/${encodeURIComponent(stepId)}/review`, { decision }),
  sandboxAction: (taskId: string, stepId: string, action: 'pause' | 'suspend' | 'resume') =>
    req<void>('POST', `/api/tasks/${taskId}/steps/${encodeURIComponent(stepId)}/sandbox/${action}`),
  axStatus: () => req<AXStatus>('GET', '/api/ax/status'),
  rerun: (id: string) => req<TaskSummary>('POST', `/api/tasks/${id}/rerun`),
  cancel: (id: string) => req<void>('POST', `/api/tasks/${id}/cancel`),
  approve: (id: string, comment = '') => req<void>('POST', `/api/tasks/${id}/approve`, { comment }),
  reject: (id: string, comment = '') => req<void>('POST', `/api/tasks/${id}/reject`, { comment }),
  files: (id: string) => req<TaskFile[]>('GET', `/api/tasks/${id}/files`),

  settings: () => req<Settings>('GET', '/api/settings'),
  saveSettings: (s: Settings) => req<Settings>('PUT', '/api/settings', s),
  models: () => req<ModelsInfo>('GET', '/api/models'),

  ontology: () => req<OntologyInfo>('GET', '/api/ontology'),
  ontologyExplain: (capability: string[]) =>
    req<OntologyTrace>('GET', `/api/ontology/explain?${capability.map((c) => `capability=${encodeURIComponent(c)}`).join('&')}`),
  ontologyQuery: (capability: string[]) =>
    req<{ required: string[]; unknown: string[]; qualified: { agent_id: string; name: string; matches: OntologyMatch[] }[] }>(
      'GET', `/api/ontology/query?${capability.map((c) => `capability=${encodeURIComponent(c)}`).join('&')}`),

  guards: () => req<{ guard_model: string; guards: GuardInfo[] }>('GET', '/api/guards'),
  checkGuards: (text: string, stage: 'input' | 'output') =>
    req<{ blocked: boolean; results: GuardResult[] }>('POST', '/api/guards/check', { text, stage }),
}
