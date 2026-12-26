import { useState } from 'react'
import type { ComponentType } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import {
  Activity,
  Bot,
  ChartColumn,
  Database,
  ExternalLink,
  FileText,
  FlaskConical,
  GitCompare,
  LayoutDashboard,
  LogOut,
  Logs,
  Menu,
  Route,
  ScrollText,
  Users,
  X,
} from 'lucide-react'
import { useAuth } from '../auth'
import { cx } from './ui'

interface NavItem {
  to: string
  label: string
  icon: ComponentType<{ className?: string }>
  end?: boolean
}

const NAV: Array<{ section?: string; items: NavItem[] }> = [
  {
    items: [{ to: '/', label: 'Dashboard', icon: LayoutDashboard, end: true }],
  },
  {
    section: 'Manage',
    items: [
      { to: '/teams', label: 'Teams & keys', icon: Users },
      { to: '/routes', label: 'Routing', icon: Route },
      { to: '/providers', label: 'Providers & models', icon: Activity },
      { to: '/prompts', label: 'Prompts', icon: FileText },
    ],
  },
  {
    section: 'Quality',
    items: [
      { to: '/evals', label: 'Evals', icon: FlaskConical },
      { to: '/experiments', label: 'Shadow & A/B', icon: GitCompare },
    ],
  },
  {
    section: 'Observe',
    items: [
      { to: '/traces', label: 'Traces', icon: ScrollText },
      { to: '/cache', label: 'Cache', icon: Database },
      { to: '/audit', label: 'Audit log', icon: Logs },
    ],
  },
]

const EXTERNAL = [
  { href: '/grafana/', label: 'Grafana', icon: ChartColumn },
  { href: '/agent/', label: 'Refund agent', icon: Bot },
]

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { logout, loginRequired } = useAuth()
  return (
    <div className="flex h-full flex-col bg-slate-950 text-slate-300">
      <div className="flex items-center gap-2.5 px-5 py-5">
        <span className="text-2xl leading-none" aria-hidden>
          🍅
        </span>
        <div className="leading-tight">
          <div className="text-sm font-semibold text-white">Tomato AI Platform</div>
          <div className="text-[11px] text-slate-500">LLM gateway admin</div>
        </div>
      </div>
      <nav className="flex-1 space-y-5 overflow-y-auto px-3 pb-4">
        {NAV.map((group, gi) => (
          <div key={gi}>
            {group.section && (
              <div className="px-2 pb-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                {group.section}
              </div>
            )}
            <div className="space-y-0.5">
              {group.items.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  onClick={onNavigate}
                  className={({ isActive }) =>
                    cx(
                      'group flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm font-medium transition-colors',
                      isActive
                        ? 'bg-tomato-500/15 text-white ring-1 ring-inset ring-tomato-500/30'
                        : 'text-slate-400 hover:bg-white/5 hover:text-white',
                    )
                  }
                >
                  {({ isActive }) => (
                    <>
                      <item.icon className={cx('h-4 w-4', isActive ? 'text-tomato-400' : 'text-slate-500 group-hover:text-slate-300')} />
                      {item.label}
                    </>
                  )}
                </NavLink>
              ))}
            </div>
          </div>
        ))}
        <div>
          <div className="px-2 pb-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-500">Links</div>
          {EXTERNAL.map((l) => (
            <a
              key={l.href}
              href={l.href}
              target="_blank"
              rel="noreferrer"
              className="group flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm font-medium text-slate-400 hover:bg-white/5 hover:text-white"
            >
              <l.icon className="h-4 w-4 text-slate-500 group-hover:text-slate-300" />
              {l.label}
              <ExternalLink className="ml-auto h-3 w-3 text-slate-600" />
            </a>
          ))}
        </div>
      </nav>
      {loginRequired && (
        <div className="border-t border-white/5 p-3">
          <button
            onClick={logout}
            className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-sm font-medium text-slate-400 hover:bg-white/5 hover:text-white"
          >
            <LogOut className="h-4 w-4" /> Log out
          </button>
        </div>
      )}
    </div>
  )
}

export function Layout() {
  const [mobileOpen, setMobileOpen] = useState(false)
  const location = useLocation()
  return (
    <div className="flex h-full min-h-screen">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-60 lg:block">
        <Sidebar />
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-slate-900/60" onClick={() => setMobileOpen(false)} />
          <aside className="absolute inset-y-0 left-0 w-64 shadow-xl">
            <button
              className="absolute right-2 top-4 z-10 rounded p-1 text-slate-400 hover:text-white"
              onClick={() => setMobileOpen(false)}
              aria-label="Close menu"
            >
              <X className="h-5 w-5" />
            </button>
            <Sidebar onNavigate={() => setMobileOpen(false)} />
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col lg:pl-60">
        <header className="sticky top-0 z-20 flex items-center gap-3 border-b border-slate-200 bg-white/90 px-4 py-3 backdrop-blur lg:hidden">
          <button className="btn btn-ghost btn-sm" onClick={() => setMobileOpen(true)} aria-label="Open menu">
            <Menu className="h-5 w-5" />
          </button>
          <span className="text-lg" aria-hidden>
            🍅
          </span>
          <span className="text-sm font-semibold">Tomato AI Platform</span>
        </header>
        <main key={location.pathname} className="mx-auto w-full max-w-[1600px] flex-1 px-4 py-6 sm:px-6 lg:px-8">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
