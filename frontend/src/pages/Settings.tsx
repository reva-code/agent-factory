import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Check, CircleCheck, OctagonX, Plus, ShieldCheck, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api, type AXSettings, type GuardResult, type Settings } from '../api'
import { Badge, Button, Card, ErrorText, Field, Input, Select, Spinner, Textarea, Toggle, clsx } from '../components/ui'

export default function SettingsPage() {
  const qc = useQueryClient()
  const settings = useQuery({ queryKey: ['settings'], queryFn: api.settings })
  const models = useQuery({ queryKey: ['models'], queryFn: api.models })
  const [s, setS] = useState<Settings | null>(null)
  const [newModel, setNewModel] = useState('')
  useEffect(() => { if (settings.data) setS(settings.data) }, [settings.data])
  const save = useMutation({
    mutationFn: () => api.saveSettings(s!),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['settings'] }); qc.invalidateQueries({ queryKey: ['models'] }) },
  })
  if (!s) return <div className="p-10"><Spinner className="mx-auto size-6" /></div>
  const num = (k: keyof Settings) => (e: { target: { value: string } }) => setS({ ...s, [k]: Number(e.target.value) })

  return (
    <form className="mx-auto max-w-3xl space-y-4 px-4 py-6 sm:px-6" onSubmit={(e) => { e.preventDefault(); save.mutate() }}>
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Settings</h1>
        <div className="flex items-center gap-2">
          {save.isSuccess && <span className="flex items-center gap-1 text-sm text-emerald-600"><Check className="size-4" /> Saved</span>}
          <Button type="submit" variant="primary" loading={save.isPending}>Save</Button>
        </div>
      </div>
      <ErrorText error={save.error} />

      <Card title="Models (LiteLLM)">
        <div className="space-y-4 p-4">
          {models.data && (
            <div className="flex flex-wrap gap-2 text-xs">
              {Object.entries(models.data.providers).map(([p, ok]) => (
                <Badge key={p} color={ok ? 'emerald' : 'amber'}>
                  {p === 'claude_code' ? `Claude Code CLI ${ok ? 'found' : 'missing'}` : `${p} key ${ok ? 'configured' : 'missing'}`}
                </Badge>
              ))}
              <Badge>embeddings: {models.data.embedder}</Badge>
            </div>
          )}
          {models.data?.litellm_proxy.enabled ? (
            <p className="rounded-lg bg-indigo-50 px-3 py-2 text-sm text-indigo-900 dark:bg-indigo-500/10 dark:text-indigo-200">
              Every model call goes through the <b>LiteLLM Proxy</b> at <span className="font-mono">{models.data.litellm_proxy.url}</span>.
              Skills ({models.data.litellm_proxy.skills_published ?? 0}, plus {models.data.litellm_proxy.plugins_published ?? 0} on its Skills page) and agents are published to it, each agent as an A2A agent card with its own key ({models.data.litellm_proxy.agent_keys ?? 0})
              {models.data.litellm_proxy.last_error ? <> (last sync failed: {models.data.litellm_proxy.last_error})</> : models.data.litellm_proxy.last_sync ? <> (last synced {new Date(models.data.litellm_proxy.last_sync).toLocaleTimeString()})</> : null}.{' '}
              <a href="http://localhost:4000/ui" target="_blank" rel="noreferrer" className="font-medium underline">Open the LiteLLM dashboard</a>
            </p>
          ) : (
            <p className="text-xs text-zinc-500">Model calls go through LiteLLM directly. To use the LiteLLM Proxy dashboard, see <span className="font-mono">litellm-proxy/README.md</span>.</p>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Default agent model" hint="Used by agents without an explicit model.">
              <Select value={s.default_model} onChange={(e) => setS({ ...s, default_model: e.target.value })}>
                {s.available_models.map((m) => <option key={m}>{m}</option>)}
              </Select>
            </Field>
            <Field label="Super Agent model" hint="Analysis, matching, agent design, synthesis.">
              <Select value={s.orchestrator_model} onChange={(e) => setS({ ...s, orchestrator_model: e.target.value })}>
                {s.available_models.map((m) => <option key={m}>{m}</option>)}
              </Select>
            </Field>
            <Field label="Reasoning effort" hint="Mapped to the provider's effort setting.">
              <Select value={s.reasoning_effort} onChange={(e) => setS({ ...s, reasoning_effort: e.target.value })}>
                {['low', 'medium', 'high', 'xhigh', 'max'].map((m) => <option key={m}>{m}</option>)}
              </Select>
            </Field>
          </div>
          <Field label="Available models" hint="claude-code/<opus|sonnet|haiku> uses your Claude subscription via the Claude Code CLI. Anything else is a LiteLLM model string (anthropic/…, openai/…, ollama/…). mock/echo works offline.">
            <div className="flex flex-wrap gap-1.5">
              {s.available_models.map((m) => (
                <span key={m} className="inline-flex items-center gap-1 rounded-md bg-zinc-100 py-0.5 pr-1 pl-2 font-mono text-xs dark:bg-zinc-800">
                  {m}
                  <button type="button" className="rounded p-0.5 hover:bg-zinc-200 dark:hover:bg-zinc-700" aria-label={`remove ${m}`}
                    onClick={() => setS({ ...s, available_models: s.available_models.filter((x) => x !== m) })}><X className="size-3" /></button>
                </span>
              ))}
            </div>
            <div className="mt-2 flex gap-2">
              <Input value={newModel} onChange={(e) => setNewModel(e.target.value)} placeholder="provider/model" className="font-mono text-xs" />
              <Button type="button" onClick={() => { if (newModel && !s.available_models.includes(newModel)) setS({ ...s, available_models: [...s.available_models, newModel] }); setNewModel('') }}><Plus className="size-4" /></Button>
            </div>
          </Field>
        </div>
      </Card>

      <Card title="Matching">
        <div className="space-y-2 p-4">
          <Field label="Find candidate agents by" hint={<>Embedding: similarity search over agent descriptions. Ontology: the Super Agent tags each subtask with capability classes and an OWL reasoner (HermiT) shortlists the agents that provide them; see <a href="/ontology" className="text-indigo-600 underline">Ontology</a>. Either way an LLM re-ranks the candidates.</>}>
            <div className="flex gap-2">
              {(['embedding', 'ontology'] as const).map((m) => (
                <Button key={m} type="button" variant={s.match_strategy === m ? 'primary' : 'secondary'} onClick={() => setS({ ...s, match_strategy: m })}>
                  {m === 'embedding' ? 'Embedding similarity' : 'Ontology reasoner'}
                </Button>
              ))}
            </div>
          </Field>
          <Field label={`Reuse threshold: ${s.match_threshold.toFixed(2)}`} hint="If the best existing agent's LLM match score is at least this, it is reused; otherwise a new agent is created.">
            <input type="range" min="0" max="1" step="0.01" value={s.match_threshold} onChange={num('match_threshold')} className="w-full accent-indigo-600" />
          </Field>
          <Toggle checked={s.require_approval_default} onChange={(v) => setS({ ...s, require_approval_default: v })} label="Require plan approval by default" />
        </div>
      </Card>

      <GuardsSettings s={s} setS={setS} />

      <AXSettingsCard s={s} setS={setS} />

      <Card title="Run limits (per task)">
        <div className="grid gap-3 p-4 sm:grid-cols-2">
          <Field label="Max LLM turns" hint="Across all agents"><Input type="number" min={1} value={s.max_turns} onChange={num('max_turns')} /></Field>
          <Field label="Max delegation depth" hint="0 disables agent-to-agent delegation"><Input type="number" min={0} value={s.max_depth} onChange={num('max_depth')} /></Field>
          <Field label="Cost budget (USD)"><Input type="number" min={0} step="0.1" value={s.max_cost_usd} onChange={num('max_cost_usd')} /></Field>
          <Field label="Token budget"><Input type="number" min={1000} step="1000" value={s.max_tokens} onChange={num('max_tokens')} /></Field>
          <Field label="Timeout (seconds)"><Input type="number" min={10} value={s.task_timeout_s} onChange={num('task_timeout_s')} /></Field>
          <Field label="Max parallel steps"><Input type="number" min={1} value={s.max_parallel} onChange={num('max_parallel')} /></Field>
          <Field label="Retries per failed step"><Input type="number" min={0} value={s.max_retries} onChange={num('max_retries')} /></Field>
        </div>
      </Card>
    </form>
  )
}

function GuardsSettings({ s, setS }: { s: Settings; setS: (s: Settings) => void }) {
  const info = useQuery({ queryKey: ['guards'], queryFn: api.guards })
  const [terms, setTerms] = useState(s.blocked_terms.join('\n'))
  const [sample, setSample] = useState('')
  const [stage, setStage] = useState<'input' | 'output'>('input')
  const test = useMutation({ mutationFn: () => api.checkGuards(sample, stage) })
  const set = (id: string, patch: Partial<Settings['guards'][string]>) =>
    setS({ ...s, guards: { ...s.guards, [id]: { ...s.guards[id], ...patch } } })

  return (
    <Card title={<span className="flex items-center gap-1.5"><ShieldCheck className="size-4 text-indigo-500" /> Content guards</span>}>
      <div className="space-y-4 p-4">
        <p className="text-sm text-zinc-500">
          Guards check each task's request before any agent runs, and the final answer before it is shown.
          <b> Block</b> stops the task; <b>Warn</b> lets it run and shows the warning. Save to apply changes.
        </p>
        <div className="divide-y divide-zinc-100 rounded-lg border border-zinc-200 dark:divide-zinc-800 dark:border-zinc-700">
          {info.data?.guards.map((g) => {
            const cfg = s.guards[g.id]
            if (!cfg) return null
            return (
              <div key={g.id} className="flex flex-col gap-3 p-3 sm:flex-row sm:items-center">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="font-medium">{g.name}</span>
                    <Badge>{g.kind === 'llm' ? 'AI check' : 'rule'}</Badge>
                  </div>
                  <p className="text-xs text-zinc-500">{g.description}</p>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  {(['input', 'output'] as const).map((st) => (
                    <label key={st} className="flex items-center gap-1.5 text-xs">
                      <input type="checkbox" checked={cfg.stages.includes(st)} disabled={!cfg.enabled}
                        onChange={(e) => set(g.id, { stages: e.target.checked ? [...cfg.stages, st] : cfg.stages.filter((x) => x !== st) })} />
                      {st === 'input' ? 'Request' : 'Answer'}
                    </label>
                  ))}
                  <Select value={cfg.action} disabled={!cfg.enabled} onChange={(e) => set(g.id, { action: e.target.value as 'block' | 'warn' })} className="w-24 py-1 text-xs">
                    <option value="block">Block</option>
                    <option value="warn">Warn</option>
                  </Select>
                  <Toggle checked={cfg.enabled} onChange={(v) => set(g.id, { enabled: v })} label={<span className="sr-only">Enable {g.name}</span>} />
                </div>
              </div>
            )
          })}
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Blocked terms" hint="One word or phrase per line. Matching ignores case.">
            <Textarea rows={4} value={terms} onChange={(e) => {
              setTerms(e.target.value)
              setS({ ...s, blocked_terms: e.target.value.split('\n').map((t) => t.trim()).filter(Boolean) })
            }} placeholder={'Project Falcon\ninternal-only'} />
          </Field>
          <Field label="Model for AI checks" hint={`Currently: ${info.data?.guard_model ?? '…'}. A small, fast model keeps checks quick.`}>
            <Select value={s.guard_model} onChange={(e) => setS({ ...s, guard_model: e.target.value })}>
              <option value="">Auto (fast model of the default provider)</option>
              {s.available_models.map((m) => <option key={m} value={m}>{m}</option>)}
            </Select>
          </Field>
        </div>

        <div className="space-y-2 rounded-lg bg-zinc-50 p-3 dark:bg-zinc-800/40">
          <div className="text-xs font-medium text-zinc-600 dark:text-zinc-400">Try the guards (uses the saved settings)</div>
          <Textarea rows={2} value={sample} onChange={(e) => setSample(e.target.value)} placeholder="Paste a request to see what the guards decide" />
          <div className="flex items-center gap-2">
            <Select value={stage} onChange={(e) => setStage(e.target.value as 'input' | 'output')} className="w-40 py-1 text-xs">
              <option value="input">as a request</option>
              <option value="output">as an answer</option>
            </Select>
            <Button type="button" size="sm" onClick={() => test.mutate()} loading={test.isPending} disabled={!sample.trim()}>Check</Button>
            {test.data && <Badge color={test.data.blocked ? 'rose' : 'emerald'}>{test.data.blocked ? 'would be blocked' : 'would run'}</Badge>}
          </div>
          <ErrorText error={test.error} />
          {test.data && <GuardResults results={test.data.results} />}
        </div>
      </div>
    </Card>
  )
}

function GuardResults({ results }: { results: GuardResult[] }) {
  if (!results.length) return <p className="text-xs text-zinc-500">No guards are enabled for this stage.</p>
  return (
    <ul className="space-y-1">
      {results.map((r) => {
        const Icon = r.verdict === 'pass' ? CircleCheck : r.verdict === 'block' ? OctagonX : AlertTriangle
        const cls = r.verdict === 'pass' ? 'text-emerald-600' : r.verdict === 'block' ? 'text-rose-600' : 'text-amber-600'
        return (
          <li key={r.guard_id} className="flex items-start gap-2 text-sm">
            <Icon className={clsx('mt-0.5 size-4 shrink-0', cls)} />
            <span><b>{r.name}</b>: {r.verdict === 'pass' ? 'passed' : r.reason}</span>
          </li>
        )
      })}
    </ul>
  )
}

function AXSettingsCard({ s, setS }: { s: Settings; setS: (s: Settings) => void }) {
  const status = useQuery({ queryKey: ['ax-status', s.ax.enabled], queryFn: api.axStatus, refetchInterval: 30_000 })
  const ax = s.ax
  const set = (patch: Partial<AXSettings>) => setS({ ...s, ax: { ...ax, ...patch } })
  const text = (k: keyof AXSettings) => (e: { target: { value: string } }) => set({ [k]: e.target.value } as Partial<AXSettings>)
  const st = status.data
  const token = st?.secrets['claude-token']

  return (
    <Card title="AX sandboxes (Google AX + Agent Substrate)">
      <div className="space-y-4 p-4">
        <p className="text-sm text-zinc-500">
          Agents set to run <b>in an AX sandbox</b> do their step as an AX Task: Claude Code in an isolated gVisor sandbox
          working on a clone of the repository below. Their change is reviewed before it is committed and, if you choose, pushed.
        </p>
        <Toggle checked={ax.enabled} onChange={(v) => set({ enabled: v })} label="Use AX for agents that run in a sandbox" />
        <div className="space-y-3 rounded-lg border border-indigo-200 p-3 dark:border-indigo-500/30">
          <Toggle checked={ax.run_all_agents} onChange={(v) => set({ run_all_agents: v, enabled: v ? true : ax.enabled })}
            label={<span><b>AX mode:</b> run the Super Agent and every agent as long-lived AX actors</span>} />
          <p className="text-xs text-zinc-500">
            Each agent gets its own gVisor sandbox (created on first use) where its model calls and tools run; the Super Agent's
            thinking runs in its own. Actors with no work are suspended to storage and woken automatically on their next job.
            They appear in the AX dashboard (localhost:8787) under "Agent Factory agents".
          </p>
          {ax.run_all_agents && (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Agent runtime image" hint="Built with backend/scripts/build_actor_image.sh"><Input value={ax.runtime_image} onChange={text('runtime_image')} className="font-mono text-xs" /></Field>
              <Field label="Suspend actors after idle (seconds)"><Input type="number" min={5} value={ax.idle_suspend_seconds} onChange={(e) => set({ idle_suspend_seconds: Number(e.target.value) })} /></Field>
              <Field label="Actor CPU"><Input value={ax.actor_cpu} onChange={text('actor_cpu')} /></Field>
              <Field label="Actor memory"><Input value={ax.actor_memory} onChange={text('actor_memory')} /></Field>
            </div>
          )}
        </div>
        {st && (
          <div className="flex flex-wrap gap-2 text-xs">
            <Badge color={st.cluster.ok ? 'emerald' : 'rose'}>
              cluster {st.cluster.ok ? `reachable · ${st.cluster.workers} workers` : `unreachable: ${st.cluster.error}`}
            </Badge>
            <Badge color={token === 'subscription token' ? 'emerald' : 'amber'}>claude-token: {token}</Badge>
            <Badge color={st.secrets['github-token'] === 'present' ? 'emerald' : 'amber'}>github-token: {st.secrets['github-token']}</Badge>
          </div>
        )}
        {token && token !== 'subscription token' && (
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
            AX agents use your Claude subscription. Run <span className="font-mono">claude setup-token</span> and put the token it prints
            (it starts with <span className="font-mono">sk-ant-oat</span>) in <span className="font-mono">{ax.secrets_dir}/claude-token</span>.
          </p>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Repository" hint="host/owner/name.git; agents clone it and push their own branch"><Input value={ax.repo} onChange={text('repo')} className="font-mono text-xs" /></Field>
          <Field label="Secrets folder" hint="claude-token and github-token; values are never shown"><Input value={ax.secrets_dir} onChange={text('secrets_dir')} className="font-mono text-xs" /></Field>
          <Field label="kubectl context"><Input value={ax.context} onChange={text('context')} className="font-mono text-xs" /></Field>
          <Field label="Atespace"><Input value={ax.atespace} onChange={text('atespace')} className="font-mono text-xs" /></Field>
        </div>
        <Field label="Task image" hint="Must contain Claude Code and git (the AX demo's ax-task-runner-claude)"><Input value={ax.image} onChange={text('image')} className="font-mono text-xs" /></Field>
        <div className="flex flex-col gap-2">
          <Toggle checked={ax.push_default} onChange={(v) => set({ push_default: v })} label="Push branches after approval by default (can be changed per request)" />
          <Toggle checked={ax.ai_review} onChange={(v) => set({ ai_review: v })} label="AI review of every diff before human review" />
          <Toggle checked={ax.suspend_while_waiting} onChange={(v) => set({ suspend_while_waiting: v })} label="Suspend sandboxes while they wait for review (frees CPU and RAM)" />
          <Toggle checked={ax.keep_finished} onChange={(v) => set({ keep_finished: v })} label="Keep finished sandboxes (for debugging)" />
        </div>
      </div>
    </Card>
  )
}
