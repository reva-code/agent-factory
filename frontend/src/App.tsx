import { useQuery } from '@tanstack/react-query'
import { Bot, History, Menu, Moon, Network, Plus, Puzzle, Settings as SettingsIcon, Sun, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { NavLink, Route, Routes, useLocation } from 'react-router-dom'
import { api } from './api'
import { clsx } from './components/ui'
import AgentsPage from './pages/Agents'
import HistoryPage from './pages/History'
import NewTaskPage from './pages/NewTask'
import OntologyPage from './pages/Ontology'
import SettingsPage from './pages/Settings'
import SkillsPage from './pages/Skills'
import TaskViewPage from './pages/TaskView'

const NAV = [
  { to: '/', label: 'New Task', icon: Plus, end: true },
  { to: '/agents', label: 'Agents', icon: Bot },
  { to: '/skills', label: 'Skills', icon: Puzzle },
  { to: '/ontology', label: 'Ontology', icon: Network },
  { to: '/tasks', label: 'Task History', icon: History },
  { to: '/settings', label: 'Settings', icon: SettingsIcon },
]

function useTheme() {
  const [dark, setDark] = useState(() => {
    try {
      const saved = localStorage.getItem('theme')
      if (saved) return saved === 'dark'
    } catch { /* storage unavailable */ }
    return window.matchMedia('(prefers-color-scheme: dark)').matches
  })
  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
    try { localStorage.setItem('theme', dark ? 'dark' : 'light') } catch { /* ignore */ }
  }, [dark])
  return [dark, setDark] as const
}

function Logo() {
  return (
    <div className="flex items-center gap-2.5">
      <img src="/favicon.svg" className="size-8" alt="" />
      <div>
        <div className="text-sm font-semibold leading-tight">Agent Factory</div>
        <div className="text-[11px] leading-tight text-zinc-500">multi-agent orchestration</div>
      </div>
    </div>
  )
}

export default function App() {
  const [dark, setDark] = useTheme()
  const [open, setOpen] = useState(false)
  const loc = useLocation()
  useEffect(() => setOpen(false), [loc.pathname])
  const models = useQuery({ queryKey: ['models'], queryFn: api.models, staleTime: 60_000 })
  const inUse = models.data ? [models.data.default_model, models.data.orchestrator_model] : []
  const noKey = models.data && !models.data.providers.anthropic && inUse.some((m) => m.startsWith('anthropic/'))
  const noCli = models.data && !models.data.providers.claude_code && inUse.some((m) => m.startsWith('claude-code/'))

  const nav = (
    <nav className="flex flex-col gap-0.5">
      {NAV.map(({ to, label, icon: Icon, end }) => (
        <NavLink
          key={to}
          to={to}
          end={end}
          className={({ isActive }) => clsx(
            'flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors',
            isActive ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300'
              : 'text-zinc-600 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-zinc-800/60',
          )}
        >
          <Icon className="size-4" /> {label}
        </NavLink>
      ))}
    </nav>
  )

  return (
    <div className="flex h-full">
      <aside className="hidden w-60 shrink-0 flex-col gap-6 border-r border-zinc-200 bg-white p-4 lg:flex dark:border-zinc-800 dark:bg-zinc-900">
        <Logo />
        {nav}
        <div className="mt-auto space-y-2 text-xs text-zinc-500">
          {models.data && (
            <div className="space-y-0.5 rounded-lg bg-zinc-50 p-2.5 dark:bg-zinc-800/50">
              <div>Model: <span className="font-mono">{models.data.default_model.replace('anthropic/', '')}</span></div>
              <div>Embeddings: <span className="font-mono">{models.data.embedder.split('/').pop()}</span></div>
              <div>Calls: {models.data.litellm_proxy.enabled
                ? <a href="http://localhost:4000/ui" target="_blank" rel="noreferrer" className="text-indigo-600 hover:underline dark:text-indigo-400">via LiteLLM Proxy ↗</a>
                : 'LiteLLM (direct)'}</div>
            </div>
          )}
          <button onClick={() => setDark(!dark)} className="flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-zinc-100 dark:hover:bg-zinc-800">
            {dark ? <Sun className="size-4" /> : <Moon className="size-4" />} {dark ? 'Light mode' : 'Dark mode'}
          </button>
        </div>
      </aside>

      {/* mobile header */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between border-b border-zinc-200 bg-white px-4 py-2.5 lg:hidden dark:border-zinc-800 dark:bg-zinc-900">
          <Logo />
          <div className="flex items-center gap-1">
            <button onClick={() => setDark(!dark)} className="rounded-lg p-2 hover:bg-zinc-100 dark:hover:bg-zinc-800" aria-label="Toggle theme">
              {dark ? <Sun className="size-4" /> : <Moon className="size-4" />}
            </button>
            <button onClick={() => setOpen(!open)} className="rounded-lg p-2 hover:bg-zinc-100 dark:hover:bg-zinc-800" aria-label="Menu">
              {open ? <X className="size-5" /> : <Menu className="size-5" />}
            </button>
          </div>
        </header>
        {open && <div className="border-b border-zinc-200 bg-white p-3 lg:hidden dark:border-zinc-800 dark:bg-zinc-900">{nav}</div>}

        {noKey && (
          <div className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
            No <span className="font-mono">ANTHROPIC_API_KEY</span> is configured on the backend. Add it to <span className="font-mono">backend/.env</span>,
            or use your Claude subscription by switching the models to <span className="font-mono">claude-code/opus</span> in Settings.
          </div>
        )}

        {noCli && (
          <div className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
            The <span className="font-mono">claude-code/*</span> models need the Claude Code CLI on the backend, and it wasn't found.
            Install it, or set <span className="font-mono">AF_CLAUDE_BIN</span>.
          </div>
        )}

        <main className="min-w-0 flex-1 overflow-y-auto">
          <Routes>
            <Route path="/" element={<NewTaskPage />} />
            <Route path="/tasks" element={<HistoryPage />} />
            <Route path="/tasks/:id" element={<TaskViewPage />} />
            <Route path="/agents" element={<AgentsPage />} />
            <Route path="/agents/:id" element={<AgentsPage />} />
            <Route path="/skills" element={<SkillsPage />} />
            <Route path="/skills/:id" element={<SkillsPage />} />
            <Route path="/ontology" element={<OntologyPage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </main>
      </div>
    </div>
  )
}
